from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import fetch_clip  # noqa: E402


class DriveUrlTests(unittest.TestCase):
    def test_uses_the_usercontent_host(self):
        # drive.google.com/uc returns a "Virus scan warning" HTML page for
        # files this size, which ffmpeg cannot read. Measured, not assumed.
        url = fetch_clip.drive_url("1PublicExample3026211014591be268")
        self.assertIn("drive.usercontent.google.com", url)
        self.assertIn("confirm=t", url)
        self.assertIn("1PublicExample3026211014591be268", url)

    def test_rejects_a_whole_url_pasted_as_an_id(self):
        with self.assertRaises(ValueError) as ctx:
            fetch_clip.drive_url("https://drive.google.com/file/d/abc123/view")
        self.assertIn("id", str(ctx.exception).lower())

    def test_rejects_an_empty_id(self):
        with self.assertRaises(ValueError):
            fetch_clip.drive_url("")


class BuildCutCommandTests(unittest.TestCase):
    def command(self, **kw):
        args = dict(start=600.0, length=20.0, out=Path("/tmp/out.mp4"))
        args.update(kw)
        return fetch_clip.build_cut_command("https://example/video.mp4", **args)

    def test_seek_comes_before_input(self):
        # THE important test. After -i, ffmpeg decodes from byte zero and
        # discards frames, pulling the whole file across the network. Before
        # -i it issues a Range request. 78 MB versus 4,741 MB.
        cmd = self.command()
        self.assertLess(cmd.index("-ss"), cmd.index("-i"))

    def test_copies_streams_rather_than_re_encoding(self):
        cmd = self.command()
        self.assertIn("-c", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy")

    def test_takes_only_the_first_video_and_audio_track(self):
        # Campaign sources carry extra tracks -- Nate Herk's have two 1080p
        # video streams plus data streams.
        cmd = self.command()
        self.assertIn("0:v:0", cmd)
        self.assertIn("0:a:0", cmd)

    def test_length_reaches_ffmpeg(self):
        cmd = self.command(length=13.5)
        self.assertEqual(cmd[cmd.index("-t") + 1], "13.5")

    def test_a_remote_read_can_resume_after_a_dropped_connection(self):
        """
        2026-08-15: pulling a 210s window died four times with
        "Connection to tcp://drive.usercontent.google.com:443 failed:
        Operation timed out", each attempt starting again from zero. At
        ~600 KB/s a window is many minutes of connection, so a drop part
        way through is normal, not exceptional. Resuming is the fix;
        retrying the whole read is not.
        """
        cmd = self.command()
        self.assertIn("-reconnect", cmd)
        self.assertIn("-reconnect_streamed", cmd)
        self.assertIn("-reconnect_on_network_error", cmd)
        # Input options are only input options if they come before -i.
        self.assertLess(cmd.index("-reconnect"), cmd.index("-i"))

    def test_a_stalled_socket_becomes_an_error_rather_than_a_hang(self):
        """
        Measured 2026-08-15: ffmpeg sat at 0% CPU with the output file
        not growing for six minutes, alive and waiting. curl over the same
        line held 652 KB/s without stalling, so the connection was fine --
        ffmpeg simply blocks forever on a paused read.

        Reconnect only fires on an ERROR. Without a read timeout there is
        never an error, so every other retry setting is dead code.
        """
        cmd = self.command()
        self.assertIn("-rw_timeout", cmd)
        self.assertLess(cmd.index("-rw_timeout"), cmd.index("-i"))
        # Microseconds, and long enough not to trip on ordinary jitter.
        self.assertGreaterEqual(int(cmd[cmd.index("-rw_timeout") + 1]),
                                10_000_000)

    def test_a_local_read_gets_no_reconnect_flags(self):
        """They are http options; a local file has nothing to reconnect to."""
        cmd = fetch_clip.build_cut_command("/tmp/local.mov", start=1.0,
                                           length=5.0, out=Path("/tmp/o.mp4"))
        self.assertNotIn("-reconnect", cmd)

    def test_negative_start_is_refused(self):
        with self.assertRaises(ValueError):
            self.command(start=-1.0)

    def test_zero_length_is_refused(self):
        with self.assertRaises(ValueError):
            self.command(length=0)


class FetchClipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_failure_explains_the_private_file_case(self):
        # A Drive file that is not link-shared returns HTML, and ffmpeg's own
        # error does not say so. The message has to.
        # attempts=1 because this is about the message, not the retry -- and
        # a remote source otherwise sits through the real backoff.
        fail = mock.Mock(returncode=1, stderr="Invalid data found", stdout="")
        with mock.patch.object(fetch_clip.subprocess, "run", return_value=fail):
            with mock.patch.object(fetch_clip, "_peek_at_source",
                                   return_value=""):
                with self.assertRaises(fetch_clip.SourceUnavailable) as ctx:
                    fetch_clip.fetch_clip("https://example/v.mp4", start=1.0,
                                          length=5.0, out=self.tmp / "o.mp4",
                                          attempts=1)
        self.assertIn("shared", str(ctx.exception).lower())

    def test_empty_output_is_treated_as_failure(self):
        # ffmpeg exits 0 when the seek lands past the end of the footage, and
        # writes a zero-byte file. That must not look like success.
        ok = mock.Mock(returncode=0, stderr="", stdout="")

        def run(cmd, **kw):
            Path(cmd[-1]).write_bytes(b"")
            return ok

        with mock.patch.object(fetch_clip.subprocess, "run", side_effect=run):
            with self.assertRaises(fetch_clip.SourceUnavailable) as ctx:
                fetch_clip.fetch_clip("https://example/v.mp4", start=99999.0,
                                      length=5.0, out=self.tmp / "o.mp4",
                                      attempts=1)
        self.assertIn("end of the footage", str(ctx.exception))

    def test_success_returns_the_path(self):
        ok = mock.Mock(returncode=0, stderr="", stdout="")

        def run(cmd, **kw):
            Path(cmd[-1]).write_bytes(b"video bytes")
            return ok

        with mock.patch.object(fetch_clip.subprocess, "run", side_effect=run), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=5.0):
            got = fetch_clip.fetch_clip("https://example/v.mp4", start=1.0,
                                        length=5.0, out=self.tmp / "o.mp4")
        self.assertTrue(got.exists())
        self.assertEqual(got.name, "o.mp4")

    def test_creates_the_output_folder(self):
        ok = mock.Mock(returncode=0, stderr="", stdout="")

        def run(cmd, **kw):
            Path(cmd[-1]).write_bytes(b"x")
            return ok

        with mock.patch.object(fetch_clip.subprocess, "run", side_effect=run), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=5.0):
            fetch_clip.fetch_clip("https://example/v.mp4", start=1.0, length=5.0,
                                  out=self.tmp / "deep" / "nested" / "o.mp4")
        self.assertTrue((self.tmp / "deep" / "nested" / "o.mp4").exists())


class TruncatedFetchTests(unittest.TestCase):
    """
    2026-08-15: a 210s window came back as 7.2 seconds of video. ffmpeg
    exited 0, the file was 25 MB, and nothing noticed. Every later run
    then REUSED that file, so one silent truncation cost the rest of the
    day -- the clips could not be built and the reason looked like a
    transcript problem.

    A short read is the normal shape of a dropped connection, so it has to
    be caught where it happens.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _run_writing_bytes(self):
        ok = mock.Mock(returncode=0, stderr="", stdout="")

        def run(cmd, **kw):
            Path(cmd[-1]).write_bytes(b"video bytes")
            return ok

        return run

    def test_a_short_window_is_refused(self):
        with mock.patch.object(fetch_clip.subprocess, "run",
                               side_effect=self._run_writing_bytes()), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=7.2):
            with self.assertRaises(fetch_clip.SourceUnavailable) as caught:
                fetch_clip.fetch_clip("https://example/v.mp4", start=330.0,
                                      length=210.0, out=self.tmp / "w.mp4",
                                      attempts=1)
        message = str(caught.exception)
        self.assertIn("7.2", message)
        self.assertIn("210", message)

    def test_the_truncated_file_is_deleted(self):
        """
        Leaving it on disk is what actually did the damage -- the next run
        found a plausible-looking file and reused it.
        """
        out = self.tmp / "w.mp4"
        with mock.patch.object(fetch_clip.subprocess, "run",
                               side_effect=self._run_writing_bytes()), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=7.2):
            with self.assertRaises(fetch_clip.SourceUnavailable):
                fetch_clip.fetch_clip("https://example/v.mp4", start=330.0,
                                      length=210.0, out=out, attempts=1)
        self.assertFalse(out.exists(), "a truncated window must not survive")

    def test_a_keyframe_sized_shortfall_is_fine(self):
        """
        Cutting with -c copy lands on keyframes, so a second or two short
        is normal and must not be treated as a failure.
        """
        with mock.patch.object(fetch_clip.subprocess, "run",
                               side_effect=self._run_writing_bytes()), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=208.6):
            got = fetch_clip.fetch_clip("https://example/v.mp4", start=330.0,
                                        length=210.0, out=self.tmp / "w.mp4")
        self.assertTrue(got.exists())

    def test_a_short_read_is_retried_before_giving_up(self):
        """A dropped connection is exactly the transient retrying is for."""
        durations = [7.2, 209.0]

        with mock.patch.object(fetch_clip.subprocess, "run",
                               side_effect=self._run_writing_bytes()), \
             mock.patch.object(fetch_clip, "probe_duration",
                               side_effect=durations), \
             mock.patch.object(fetch_clip.time, "sleep"):
            got = fetch_clip.fetch_clip("https://example/v.mp4", start=330.0,
                                        length=210.0, out=self.tmp / "w.mp4",
                                        attempts=2)
        self.assertTrue(got.exists())

    def test_an_unreadable_window_is_refused_rather_than_assumed_good(self):
        def boom(*a, **kw):
            raise fetch_clip.SourceUnavailable("no readable duration")

        with mock.patch.object(fetch_clip.subprocess, "run",
                               side_effect=self._run_writing_bytes()), \
             mock.patch.object(fetch_clip, "probe_duration", side_effect=boom):
            with self.assertRaises(fetch_clip.SourceUnavailable):
                fetch_clip.fetch_clip("https://example/v.mp4", start=330.0,
                                      length=210.0, out=self.tmp / "w.mp4",
                                      attempts=1)


class ProbeDurationTests(unittest.TestCase):
    def test_parses_the_duration(self):
        ok = mock.Mock(returncode=0, stdout="1214.263050\n", stderr="")
        with mock.patch.object(fetch_clip.subprocess, "run", return_value=ok):
            self.assertAlmostEqual(
                fetch_clip.probe_duration("https://example/v.mp4"), 1214.26305)

    def test_unreadable_source_raises(self):
        fail = mock.Mock(returncode=1, stdout="", stderr="404 Not Found")
        with mock.patch.object(fetch_clip.subprocess, "run", return_value=fail):
            with self.assertRaises(fetch_clip.SourceUnavailable):
                fetch_clip.probe_duration("https://example/v.mp4")

    def test_html_instead_of_video_raises(self):
        ok = mock.Mock(returncode=0, stdout="\n", stderr="")
        with mock.patch.object(fetch_clip.subprocess, "run", return_value=ok):
            with self.assertRaises(fetch_clip.SourceUnavailable):
                fetch_clip.probe_duration("https://example/v.mp4")


class RetryOnATransientRefusal(unittest.TestCase):
    """
    Measured 2026-08-14 against the real Nate Herk source: Drive serves the
    file happily, then refuses a burst of requests, then serves it again a
    minute later. Two separate failure shapes were seen --

        Unexpected offset: expected 4489591448, got 0
        Error opening input: Invalid data found when processing input

    -- and both cleared on their own. The first is Drive ignoring the Range
    header and replaying the file from byte 0; the second is the same thing
    surfacing as an unreadable container.

    Without a retry, a single throttled request loses the whole clip and
    the caller sees a "check the file is shared" message that is simply
    wrong. CONTEXT.md's rule is "if a step breaks AFTER RETRIES, stop and
    explain" -- there were no retries to break after.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "clip.mp4"
        self.addCleanup(self._tmp.cleanup)

        # Every retry asks the server what it actually said, to tell a
        # quota block apart from a transient. Left unmocked that is a real
        # HTTP request per failed attempt, which hangs the suite.
        peek = mock.patch.object(fetch_clip, "_peek_at_source",
                                 return_value="")
        peek.start()
        self.addCleanup(peek.stop)

    def _run_that_fails_then_works(self, failures: int):
        calls = {"n": 0}

        def run(command, **kwargs):
            calls["n"] += 1
            if calls["n"] <= failures:
                return mock.Mock(returncode=1, stdout="",
                                 stderr="Invalid data found when processing input")
            self.out.write_bytes(b"video bytes")
            return mock.Mock(returncode=0, stdout="", stderr="")

        return run, calls

    def test_a_transient_failure_is_retried_and_succeeds(self):
        run, calls = self._run_that_fails_then_works(failures=2)
        with mock.patch.object(fetch_clip.subprocess, "run", side_effect=run), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=5.0), \
             mock.patch.object(fetch_clip.time, "sleep"):
            got = fetch_clip.fetch_clip("https://example/v.mov", start=1,
                                        length=5, out=self.out)
        self.assertEqual(got, self.out)
        self.assertEqual(calls["n"], 3)

    def test_it_gives_up_rather_than_retrying_for_ever(self):
        always_fails = mock.Mock(returncode=1, stdout="", stderr="nope")
        with mock.patch.object(fetch_clip.subprocess, "run",
                               return_value=always_fails):
            with mock.patch.object(fetch_clip.time, "sleep"):
                with self.assertRaises(fetch_clip.SourceUnavailable):
                    fetch_clip.fetch_clip("https://example/v.mov", start=1,
                                          length=5, out=self.out, attempts=3)

    def test_it_backs_off_between_attempts_instead_of_hammering(self):
        # Retrying a rate limit immediately is how a transient refusal
        # becomes a persistent one.
        always_fails = mock.Mock(returncode=1, stdout="", stderr="nope")
        with mock.patch.object(fetch_clip.subprocess, "run",
                               return_value=always_fails):
            with mock.patch.object(fetch_clip.time, "sleep") as slept:
                with self.assertRaises(fetch_clip.SourceUnavailable):
                    fetch_clip.fetch_clip("https://example/v.mov", start=1,
                                          length=5, out=self.out, attempts=3)
        waits = [call.args[0] for call in slept.call_args_list]
        self.assertEqual(len(waits), 2)          # no sleep after the last try
        self.assertGreater(waits[1], waits[0])   # and it lengthens

    def test_a_local_file_is_not_retried(self):
        # A missing local path is not going to fix itself, and retrying it
        # just makes the failure slower to report.
        always_fails = mock.Mock(returncode=1, stdout="", stderr="No such file")
        with mock.patch.object(fetch_clip.subprocess, "run",
                               return_value=always_fails) as run:
            with self.assertRaises(fetch_clip.SourceUnavailable):
                fetch_clip.fetch_clip("/tmp/nope.mov", start=1, length=5,
                                      out=self.out)
        self.assertEqual(run.call_count, 1)

    def test_a_quota_block_is_named_and_not_retried(self):
        # Measured 2026-08-14: all five Nate Herk sources went to
        # "Google Drive - Quota exceeded" after a session of frame-grabbing.
        # Drive answers a plain GET with an HTML page and ffmpeg reports it
        # as "Invalid data found", which reads like a corrupt file.
        #
        # Retrying a quota block is pure waste -- it resets on a timer, not
        # on persistence -- and the old message told the reader to check
        # the file was shared, which was simply wrong.
        quota = mock.Mock(
            returncode=1, stdout="",
            stderr="Error opening input: Invalid data found when processing input")

        def looks_like_quota(url, timeout=None):
            return "<title>Google Drive - Quota exceeded</title>"

        with mock.patch.object(fetch_clip.subprocess, "run",
                               return_value=quota) as run:
            with mock.patch.object(fetch_clip, "_peek_at_source",
                                   side_effect=looks_like_quota):
                with mock.patch.object(fetch_clip.time, "sleep"):
                    with self.assertRaises(fetch_clip.SourceUnavailable) as caught:
                        fetch_clip.fetch_clip("https://drive.example/v.mov",
                                              start=1, length=5, out=self.out)
        message = str(caught.exception).lower()
        self.assertIn("quota", message)
        self.assertEqual(run.call_count, 1)

    def test_an_empty_output_counts_as_a_failure_worth_retrying(self):
        # ffmpeg can exit 0 having written nothing when the range request
        # came back empty. That is the same transient, not a success.
        calls = {"n": 0}

        def run(command, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                self.out.write_bytes(b"")
                return mock.Mock(returncode=0, stdout="", stderr="")
            self.out.write_bytes(b"video bytes")
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(fetch_clip.subprocess, "run", side_effect=run), \
             mock.patch.object(fetch_clip, "probe_duration", return_value=5.0), \
             mock.patch.object(fetch_clip.time, "sleep"):
            fetch_clip.fetch_clip("https://example/v.mov", start=1,
                                  length=5, out=self.out)
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
