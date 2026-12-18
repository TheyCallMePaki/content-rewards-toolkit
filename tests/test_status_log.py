"""
Reading the build log without ever being wrong about it.

The log is the only record of what a build did, and it is append-only
across every run this project has made. Three things must hold:

  * Only the LAST run is reported. An old "=== done ===" from yesterday
    must never be read as today's state.
  * An unrecognised line changes nothing. Tracebacks, whisper output and
    multi-line error messages are all in there, and a status page that
    crashes on one is worse than no page.
  * A failure is distinguished from a skip. "skipped -- ..." means the
    build moved on; "STOPPED --" means it did not.

Every fixture below is real text copied from logs/build_clips.log.
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from status import (  # noqa: E402
    Run,
    ago,
    liveness,
    parse_log,
    is_build_command,
    probe_build_process,
    read_log,
)


FULL_RUN = """\
[2026-08-20 03:45:40] === build_clips sample-campaign starting ===
[2026-08-20 03:45:40] sample-campaign: 1/6 clips posted, 5 allowed now
[2026-08-20 03:45:40] plan: 1 moment(s) from 17oW3PbnneBc, window 455s +60s
[2026-08-20 03:45:41] reusing the window already on disk: sample-campaign-455s+60s.mp4 (60s)
[2026-08-20 03:45:41] transcribing the window (once -- whisper is not deterministic)
[2026-08-20 03:52:12] 266 words
[2026-08-20 03:52:12] --- vid2: the definition and the payoff in one breath
[2026-08-20 03:52:12]   cut 44.7s +15.0s (moment at 3.3s into the clip)
[2026-08-20 03:52:12]   rendering vid2 (15.0s, framing fit)
[2026-08-20 03:56:03]   rendered [Nate Herk] clipping vid2.mp4
[2026-08-20 03:56:03] uploading vid2 as PRIVATE
[2026-08-20 03:58:41]   up: https://www.youtube.com/watch?v=Z1Lgi3QzHNQ
[2026-08-20 03:58:41] === done ===
"""


class ParsesTheLastRun(unittest.TestCase):

    def test_no_runs_at_all_is_None_not_an_empty_run(self):
        # "No build has run yet" is a real answer. An empty Run would be
        # indistinguishable from a run that started and did nothing.
        self.assertIsNone(parse_log(""))
        self.assertIsNone(parse_log("[2026-08-20 03:45:40] some other line\n"))

    def test_reads_the_campaign_and_start_time_from_the_header(self):
        run = parse_log(FULL_RUN)
        self.assertEqual(run.campaign, "sample-campaign")
        self.assertEqual(run.started, datetime(2026, 8, 20, 3, 45, 40))

    def test_earlier_runs_are_ignored_entirely(self):
        older = FULL_RUN + (
            "[2026-08-20 15:52:34] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:52:34] fetching ONE window: 60s from 455s\n"
        )
        run = parse_log(older)
        self.assertEqual(run.started, datetime(2026, 8, 20, 15, 52, 34))
        self.assertFalse(run.finished)         # the OLD run finished, not this one
        self.assertEqual(run.current, "fetch")

    def test_walks_the_whole_chain_in_order(self):
        run = parse_log(FULL_RUN)
        self.assertEqual(
            run.stage_names,
            ["fetch", "transcribe", "cut", "render", "upload", "done"],
        )
        self.assertTrue(run.finished)
        self.assertEqual(run.failure, "")

    def test_current_is_the_furthest_stage_reached(self):
        run = parse_log(FULL_RUN)
        self.assertEqual(run.current, "done")

    def test_last_at_is_the_final_timestamped_line(self):
        run = parse_log(FULL_RUN)
        self.assertEqual(run.last_at, datetime(2026, 8, 20, 3, 58, 41))

    def test_a_fetch_that_downloads_counts_the_same_as_a_reuse(self):
        text = (
            "[2026-08-20 15:52:34] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:52:34] fetching ONE window: 60s from 455s\n"
            "[2026-08-20 15:56:45] got 230 MB\n"
        )
        self.assertEqual(parse_log(text).current, "fetch")

    def test_stage_detail_keeps_the_logs_own_words(self):
        run = parse_log(FULL_RUN)
        render = [s for s in run.stages if s.name == "render"][0]
        self.assertEqual(render.detail, "rendering vid2 (15.0s, framing fit)")
        self.assertEqual(render.at, datetime(2026, 8, 20, 3, 52, 12))

    def test_the_uploaded_url_survives_the_done_line_after_it(self):
        # "up: <url>" is the only place the log names the video, and
        # "=== done ===" lands on the same stage immediately after it. If
        # the URL were kept as that stage's detail it would be overwritten,
        # and the finished message could never say what went up.
        run = parse_log(FULL_RUN)
        self.assertEqual(run.uploads,
                         ["https://www.youtube.com/watch?v=Z1Lgi3QzHNQ"])
        self.assertEqual(run.current, "done")


class SurvivesRealLogNoise(unittest.TestCase):

    def test_an_unknown_line_leaves_the_stage_where_it_was(self):
        text = (
            "[2026-08-20 03:45:40] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 03:45:41] transcribing the window\n"
            "[2026-08-20 03:52:12] 266 words\n"
            "[2026-08-20 03:52:12] 1 span(s) already published from this source\n"
        )
        self.assertEqual(parse_log(text).current, "transcribe")

    def test_lines_with_no_timestamp_do_not_break_the_parse(self):
        # Tracebacks and multi-line STOPPED messages wrap without a stamp.
        text = (
            "[2026-08-20 03:39:03] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 03:39:38] STOPPED -- could not read the footage:\n"
            "Google Drive has cut off this file: its public download quota\n"
            "is used up. Retrying will not help.\n"
        )
        run = parse_log(text)
        self.assertIn("could not read the footage", run.failure)
        self.assertEqual(run.last_at, datetime(2026, 8, 20, 3, 39, 38))

    def test_skipped_is_not_a_failure(self):
        # The build moved on to the next moment. Reporting this as failed
        # would cry wolf on a completely normal run.
        text = (
            "[2026-08-20 15:59:20] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:59:20]   skipped -- Every sentence is already used.\n"
        )
        self.assertEqual(parse_log(text).failure, "")

    def test_every_way_a_build_reports_giving_up_is_a_failure(self):
        for marker in ("STOPPED -- nothing rendered.",
                       "  RENDER FAILED -- libx264 failed.",
                       "  UPLOAD FAILED -- quota",
                       "  DESCRIPTION REFUSED -- missing disclosure",
                       "CRASHED:"):
            with self.subTest(marker=marker):
                text = (
                    "[2026-08-20 15:59:20] === build_clips sample-campaign starting ===\n"
                    f"[2026-08-20 15:59:21] {marker}\n"
                )
                self.assertTrue(parse_log(text).failure,
                                f"{marker!r} should read as a failure")

    def test_a_failure_after_a_stage_keeps_the_stage_it_failed_at(self):
        text = (
            "[2026-08-20 15:52:34] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:52:34] fetching ONE window: 60s from 455s\n"
            "[2026-08-20 15:53:00] STOPPED -- could not read the footage\n"
        )
        run = parse_log(text)
        self.assertEqual(run.current, "fetch")
        self.assertIn("could not read the footage", run.failure)

    def test_a_skip_mentioning_cutting_is_not_the_cut_stage(self):
        # src/pick_span.py raises "There are no words to cut on." for an
        # ordinary empty-speech window, and build_clips logs it as a skip.
        # It contains "cut " -- an unanchored match read that as the cut
        # stage, so a build that passed over a moment reported as having
        # cut one.
        text = (
            "[2026-08-20 15:59:20] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:59:20] transcribing the window\n"
            "[2026-08-20 15:59:21]   skipped -- There are no words to cut on.\n"
        )
        run = parse_log(text)
        self.assertEqual(run.current, "transcribe")
        self.assertEqual(run.failure, "")

    def test_prose_mentioning_a_failure_word_is_not_a_failure(self):
        # Only a line that STARTS with a failure marker is one.
        text = (
            "[2026-08-20 15:59:20] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 15:59:21]   skipped -- the previous run STOPPED here\n"
        )
        self.assertEqual(parse_log(text).failure, "")


class ReadingTheFile(unittest.TestCase):

    def test_a_missing_log_is_None_not_a_crash(self):
        self.assertIsNone(read_log(Path("/nowhere/does/this/exist.log")))


class TheRenderMarkerIsRealAndStaysReal(unittest.TestCase):
    """
    src/render.py prints "Rendering shot N of M" to STDOUT, which under the
    watcher lands in logs/quota_watch.out and under a manual run lands in a
    nohup file. It is NOT in logs/build_clips.log -- measured, grep -c
    returns 0. So scripts/build_clips.py writes its own line, and this test
    is what stops someone rewording it and silently blinding the status
    page. A marker nothing emits is the same failure as a config value
    nothing reads: authoritative-looking and false.
    """

    BUILD_CLIPS = (Path(__file__).resolve().parent.parent
                   / "scripts" / "build_clips.py")

    def test_build_clips_still_emits_the_marker(self):
        source = self.BUILD_CLIPS.read_text()
        self.assertIn('say(f"  rendering {name}', source,
                      "scripts/build_clips.py no longer logs the start of "
                      "the render, so src/status.py cannot tell a live "
                      "render from a dead one.")

    def test_the_marker_it_emits_parses_as_the_render_stage(self):
        text = (
            "[2026-08-20 03:52:12] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 03:52:12]   cut 44.7s +15.0s (moment at 3.3s)\n"
            "[2026-08-20 03:52:12]   rendering vid2 (15.0s, framing fit)\n"
        )
        run = parse_log(text)
        self.assertEqual(run.current, "render")


class Liveness(unittest.TestCase):
    """
    The reason this page exists.

    Twice in session 6 a build was killed mid-render and the log simply
    stopped. Anything reading only the log would have shown "rendering"
    for hours. So the answer comes from a process check, and the log only
    says where it had got to.
    """

    NOW = datetime(2026, 8, 20, 4, 30, 0)

    MID_RENDER = (
        "[2026-08-20 04:26:00] === build_clips sample-campaign starting ===\n"
        "[2026-08-20 04:26:00]   cut 44.7s +15.0s (moment at 3.3s)\n"
        "[2026-08-20 04:26:00]   rendering vid2 (15.0s, framing fit)\n"
    )

    def test_no_run_at_all_says_so_plainly(self):
        state = liveness(None, now=self.NOW, alive=False)
        self.assertEqual(state.state, "none")
        self.assertIn("No build has run yet", state.headline)

    def test_alive_and_mid_render_is_running(self):
        state = liveness(parse_log(self.MID_RENDER), now=self.NOW, alive=True)
        self.assertEqual(state.state, "running")
        self.assertIn("render", state.headline)
        self.assertIn("4 min", state.headline)

    def test_mid_render_with_no_process_is_DEAD(self):
        # The case that cost two builds. Same log, opposite answer.
        state = liveness(parse_log(self.MID_RENDER), now=self.NOW, alive=False)
        self.assertEqual(state.state, "dead")
        self.assertIn("STOPPED", state.headline)
        self.assertIn("no process running", state.headline)
        self.assertIn("render", state.detail)

    def test_a_completed_run_is_finished_and_names_the_video(self):
        state = liveness(parse_log(FULL_RUN), now=self.NOW, alive=False)
        self.assertEqual(state.state, "finished")
        self.assertIn("Z1Lgi3QzHNQ", state.detail)

    def test_a_stopped_run_is_failed_and_says_why(self):
        text = (
            "[2026-08-20 04:26:00] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 04:26:00] fetching ONE window: 60s from 455s\n"
            "[2026-08-20 04:27:00] STOPPED -- could not read the footage\n"
        )
        state = liveness(parse_log(text), now=self.NOW, alive=False)
        self.assertEqual(state.state, "failed")
        self.assertIn("could not read the footage", state.detail)

    def test_a_failed_run_still_counts_as_running_while_the_process_lives(self):
        # A build that logged UPLOAD FAILED for clip 1 is still working on
        # clip 2. A process is evidence of the present; the log is not.
        text = (
            "[2026-08-20 04:26:00] === build_clips sample-campaign starting ===\n"
            "[2026-08-20 04:27:00]   UPLOAD FAILED -- transient\n"
        )
        state = liveness(parse_log(text), now=self.NOW, alive=True)
        self.assertEqual(state.state, "running")

    def test_a_broken_probe_says_unknown_not_dead(self):
        # Claiming "dead" because pgrep would not run is a confident wrong
        # answer, which is the one thing this page may never give.
        state = liveness(parse_log(self.MID_RENDER), now=self.NOW, alive=None)
        self.assertEqual(state.state, "unknown")
        self.assertIn("could not check", state.headline.lower())


class Ago(unittest.TestCase):

    def test_reads_like_a_person_wrote_it(self):
        self.assertEqual(ago(30), "just now")
        self.assertEqual(ago(60), "1 min")
        self.assertEqual(ago(4 * 60), "4 min")
        self.assertEqual(ago(90 * 60), "1h 30m")
        self.assertEqual(ago(3 * 3600), "3h 0m")
        self.assertEqual(ago(50 * 3600), "2 days")


class TheProcessProbe(unittest.TestCase):

    def test_returns_a_bool_or_None_and_never_raises(self):
        result = probe_build_process()
        self.assertIn(result, (True, False, None))

    def test_no_build_is_running_right_now(self):
        # This test suite is not a build. If this fails, something really
        # is running -- check with: pgrep -fl build_clips.py
        self.assertIn(probe_build_process(), (False, None))


class TellsABuildFromSomethingMentioningOne(unittest.TestCase):
    """The probe must not call an editor or a grep a running build.

    Matching "build_clips.py" anywhere in a command line is what an open
    editor, a grep for the file, and a git log on it all look like. Every
    one of those would report a DEAD build as running -- the confident
    wrong answer this module exists to prevent, in the one place where it
    would hide exactly the failure the page was built to catch.
    """

    def test_the_real_invocation_counts(self):
        self.assertTrue(is_build_command(
            "./venv/bin/python scripts/build_clips.py --campaign sample-campaign"))

    def test_the_shebang_invocation_counts(self):
        # Running ./scripts/build_clips.py directly: the kernel execs the
        # interpreter, so ps shows python3, not env.
        self.assertTrue(is_build_command("python3 ./scripts/build_clips.py"))

    def test_a_grep_for_the_file_is_not_a_build(self):
        self.assertFalse(is_build_command("grep -n cut scripts/build_clips.py"))

    def test_an_editor_holding_the_file_open_is_not_a_build(self):
        self.assertFalse(is_build_command("vim scripts/build_clips.py"))

    def test_an_editor_holding_a_python_file_too_is_not_a_build(self):
        # The tempting fix -- "python appears somewhere before the script
        # name" -- passes every test above and still fails this one.
        self.assertFalse(is_build_command(
            "vim src/python_utils.py scripts/build_clips.py"))

    def test_a_git_log_on_the_file_is_not_a_build(self):
        self.assertFalse(is_build_command("git log -- scripts/build_clips.py"))

    def test_python_running_something_else_is_not_a_build(self):
        self.assertFalse(is_build_command("python3 src/status.py"))

    def test_an_empty_command_is_not_a_build(self):
        self.assertFalse(is_build_command(""))
        self.assertFalse(is_build_command("   "))


class ARecoveredFailureIsNotAStoppedBuild(unittest.TestCase):
    """Reaching "=== done ===" outranks a failure the build walked past.

    build_clips catches RENDER FAILED and UPLOAD FAILED per clip and
    carries on to the next moment, so Run.failure holds the last failure
    line SEEN, not "the run ended badly". Checking it before finished gave
    "Build stopped at 'done'" -- self-contradictory -- and threw away the
    uploaded video id, which is the one thing the finished state exists to
    report. The failure still has to be visible; it just must not be
    dressed up as the build having stopped.
    """

    def _finished_with_a_recovered_failure(self):
        return parse_log(
            "[2026-08-22 03:00:00] === build_clips sample-campaign starting ===\n"
            "[2026-08-22 03:01:00] transcribing the window\n"
            "[2026-08-22 03:02:00] UPLOAD FAILED -- transient\n"
            "[2026-08-22 03:03:00]   uploading vid3\n"
            "[2026-08-22 03:04:00] up: https://youtu.be/XYZ\n"
            "[2026-08-22 03:05:00] === done ===\n")

    def test_it_reports_finished_not_failed(self):
        state = liveness(self._finished_with_a_recovered_failure(),
                         now=datetime(2026, 8, 22, 3, 35, 0), alive=False)
        self.assertEqual(state.state, "finished")

    def test_it_still_names_the_video_that_landed(self):
        state = liveness(self._finished_with_a_recovered_failure(),
                         now=datetime(2026, 8, 22, 3, 35, 0), alive=False)
        self.assertIn("XYZ", state.detail)

    def test_it_does_not_hide_that_something_failed(self):
        state = liveness(self._finished_with_a_recovered_failure(),
                         now=datetime(2026, 8, 22, 3, 35, 0), alive=False)
        self.assertIn("UPLOAD FAILED", state.detail)

    def test_a_run_that_failed_and_never_finished_is_still_failed(self):
        run = parse_log(
            "[2026-08-22 03:00:00] === build_clips sample-campaign starting ===\n"
            "[2026-08-22 03:01:00] transcribing the window\n"
            "[2026-08-22 03:02:00] STOPPED -- target of 18s is outside "
            "20-59s\n")
        state = liveness(run, now=datetime(2026, 8, 22, 3, 35, 0),
                         alive=False)
        self.assertEqual(state.state, "failed")


if __name__ == "__main__":
    unittest.main()
