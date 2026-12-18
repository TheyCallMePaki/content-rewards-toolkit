#!/usr/bin/env python3
"""
Tests for config loading in src/render.py.

Run:
    ./venv/bin/python -m unittest discover -s tests

WHY THIS EXISTS

config/editing.yaml says at the top: "Tune numbers here -- never hardcode
them in src/." A campaign can override any of it. The failure mode of a
merge like this is silence: the override sits in the file looking
authoritative and the render ignores it, and nobody finds out because the
clip still renders.

So the merge is tested on the specific thing it must do -- replace what
the campaign names, keep everything it does not.
"""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from render import RenderError, load_config  # noqa: E402

EDITING = """\
output:
  width: 1080
  height: 1920
  fps: 30
  video_codec: h264_videotoolbox
  audio_bitrate: "192k"
pacing:
  cut_every_min_sec: 2.0
  cut_every_max_sec: 4.0
length:
  hard_max_sec: 59
  hard_min_sec: 8
captions:
  font: "Arial Bold"
  font_size: 92
"""

CAMPAIGN = """\
campaign:
  name: "What Are the Odds"
layout:
  source_width: 1920
  source_height: 1080
  speakers:
    red:
      face_box: "200:200:250:250"
      framings:
        med: "crop=608:1080:0:0"
        tight: "crop=470:835:70:63"
    dark:
      face_box: "200:200:1520:250"
      framings:
        med: "crop=608:1080:1286:0"
        tight: "crop=470:835:1355:63"
  stack:
    - "crop=1080:960:0:60"
    - "crop=1080:960:840:60"
"""


class ConfigOnDisk:
    """A throwaway config/ tree, so tests never depend on the real one."""

    def __init__(self, campaign: str = CAMPAIGN, editing: str = EDITING):
        self.campaign, self.editing = campaign, editing

    def __enter__(self):
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        (root / "campaigns").mkdir(parents=True)
        (root / "editing.yaml").write_text(textwrap.dedent(self.editing))
        (root / "campaigns" / "test-show.yaml").write_text(
            textwrap.dedent(self.campaign))
        return root

    def __exit__(self, *exc):
        self._dir.cleanup()


class LoadingACampaign(unittest.TestCase):

    def test_the_layout_comes_from_the_campaign_file(self):
        with ConfigOnDisk() as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(sorted(loaded.layout.speakers), ["dark", "red"])

    def test_the_editing_standard_is_the_base(self):
        with ConfigOnDisk() as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.width, 1080)
        self.assertEqual(loaded.height, 1920)
        self.assertEqual(loaded.fps, 30)

    def test_pacing_is_read_from_config_not_hardcoded(self):
        with ConfigOnDisk() as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.min_shot, 2.0)
        self.assertEqual(loaded.max_shot, 4.0)

    def test_the_exact_campaign_name_is_available_for_the_filename(self):
        # Output files are exactly "[CampaignName] clipping vid1" -- the
        # name has to be the campaign's, not the slug.
        with ConfigOnDisk() as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.campaign_name, "What Are the Odds")


class CampaignOverrides(unittest.TestCase):

    def test_a_campaign_can_shorten_the_maximum_clip_length(self):
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              length:
                hard_max_sec: 30
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.hard_max_sec, 30)

    def test_an_override_leaves_its_neighbours_alone(self):
        # The merge must be deep. A shallow one would replace the whole
        # `length:` block and silently drop hard_min_sec.
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              length:
                hard_max_sec: 30
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.hard_min_sec, 8)

    def test_a_campaign_can_slow_the_cutting_rhythm(self):
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              pacing:
                cut_every_max_sec: 6.0
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.max_shot, 6.0)
        self.assertEqual(loaded.min_shot, 2.0)

    def test_a_null_override_does_not_wipe_the_default(self):
        # _template.yaml ships every override key set to null. Read
        # naively that blanks the editing standard on every campaign.
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              length:
                hard_max_sec: null
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.hard_max_sec, 59)


class RefusingToGuess(unittest.TestCase):

    def test_an_unknown_campaign_says_so(self):
        with ConfigOnDisk() as config_dir:
            with self.assertRaises(RenderError) as caught:
                load_config("no-such-show", config_dir=config_dir)
        self.assertIn("no-such-show", str(caught.exception))

    def test_a_campaign_with_no_layout_block_says_what_to_add(self):
        with ConfigOnDisk(campaign="campaign:\n  name: x\n") as config_dir:
            with self.assertRaises(RenderError) as caught:
                load_config("test-show", config_dir=config_dir)
        self.assertIn("layout", str(caught.exception).lower())

    def test_a_campaign_whose_name_is_still_the_slug_is_refused(self):
        # campaign_intake.py writes the slug into `name` as a placeholder
        # and tells the operator to replace it. If it reaches a render unchanged,
        # every output file is named after the slug -- and the filenames
        # are what the campaign checks on submission.
        campaign = CAMPAIGN.replace('"What Are the Odds"', '"test-show"')
        with ConfigOnDisk(campaign=campaign) as config_dir:
            with self.assertRaises(RenderError) as caught:
                load_config("test-show", config_dir=config_dir)
        self.assertIn("name", str(caught.exception).lower())

    def test_a_campaign_with_a_blank_name_is_refused(self):
        campaign = CAMPAIGN.replace('"What Are the Odds"', '""')
        with ConfigOnDisk(campaign=campaign) as config_dir:
            with self.assertRaises(RenderError):
                load_config("test-show", config_dir=config_dir)


class CaptionStyleReachesTheRenderer(unittest.TestCase):
    """
    editing.yaml has always carried a `captions:` block, and render.py has
    always called build_ass() without passing it. So every value in it --
    font, size, colours, safe-zone margins -- was decoration: it looked
    authoritative in the file and changed nothing on screen.

    That is the exact failure this module's docstring warns about, so it
    gets the same treatment: load_config must carry the block out, and the
    renderer must hand it to the caption builder.
    """

    def test_the_caption_block_is_carried_out_of_the_config(self):
        with ConfigOnDisk() as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.captions.get("font"), "Arial Bold")

    def test_a_campaign_can_change_the_caption_font(self):
        # CONTEXT.md: one font per video, and the font may differ between
        # videos. That is only true if the campaign file can set it.
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              captions:
                font: "Arial Black"
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.captions["font"], "Arial Black")

    def test_changing_the_font_leaves_the_other_caption_values_alone(self):
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              captions:
                font: "Arial Black"
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.captions["font_size"], 92)

    def test_the_font_actually_lands_in_the_subtitle_file(self):
        # The whole point. A config value that never reaches libass is
        # indistinguishable from no config value at all.
        sys.path.insert(
            0, str(Path(__file__).resolve().parent.parent / "src"))
        from captions import build_ass
        from transcribe import Word

        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              captions:
                font: "Arial Black"
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)

        ass = build_ass([Word("hello", 0.0, 0.5)], config=loaded.captions)
        self.assertIn("Arial Black", ass)
        self.assertNotIn("Arial Bold", ass)


class StylePresets(unittest.TestCase):
    """Two named edit styles, layered on the same editing.yaml.

    Four clips are going out to find which pacing holds attention, so both
    variants have to come out of one standard rather than one being a
    hand-edit of the other. Anything a preset does not mention stays
    exactly as editing.yaml left it.
    """

    def test_no_style_renders_the_unchanged_standard(self):
        plain = load_config("sample-campaign")
        self.assertGreater(plain.max_shot, 0)

    def test_calm_cuts_slower_than_energy(self):
        calm = load_config("sample-campaign", style="calm")
        energy = load_config("sample-campaign", style="energy")
        self.assertGreater(calm.min_shot, energy.min_shot)
        self.assertGreater(calm.max_shot, energy.max_shot)

    def test_a_preset_leaves_untouched_keys_alone(self):
        plain = load_config("sample-campaign")
        calm = load_config("sample-campaign", style="calm")
        self.assertEqual(calm.width, plain.width)
        self.assertEqual(calm.fps, plain.fps)
        self.assertEqual(calm.captions, plain.captions)

    def test_neither_preset_touches_the_hook(self):
        # The hook is held constant on purpose: it is the single biggest
        # driver of retention, so letting it vary would swamp the pacing
        # difference these four clips exist to measure. Asserted against
        # the presets themselves, since ClipConfig does not surface hook.
        import yaml
        raw = yaml.safe_load(
            (Path(__file__).resolve().parent.parent
             / "config" / "editing.yaml").read_text())
        for name, preset in (raw.get("styles") or {}).items():
            with self.subTest(style=name):
                self.assertNotIn("hook", preset)
                self.assertNotIn("captions", preset)

    def test_both_presets_stay_inside_the_static_shot_cap(self):
        for name in ("calm", "energy"):
            with self.subTest(style=name):
                config = load_config("sample-campaign", style=name)
                self.assertLess(config.max_shot, 7.0)
                self.assertLessEqual(config.min_shot, config.max_shot)

    def test_an_unknown_style_says_which_ones_exist(self):
        with self.assertRaises(RenderError) as caught:
            load_config("sample-campaign", style="clam")
        message = str(caught.exception)
        self.assertIn("clam", message)
        self.assertIn("calm", message)
        self.assertIn("energy", message)


if __name__ == "__main__":
    unittest.main()


class TheX264PresetIsConfigurable(unittest.TestCase):
    """
    2026-08-16: h264_videotoolbox was measured at ~50x SLOWER than
    software x264 on this Mac -- 188s to encode 3 seconds, against 3.9s
    for libx264 ultrafast. It had been chosen on the assumption that a
    hardware encoder must be faster, and it cost 30 minutes a clip.

    The preset has to come from config so the speed/quality trade can be
    changed without editing code.
    """

    def test_the_preset_is_read_from_config(self):
        campaign = CAMPAIGN + textwrap.dedent("""\
            editing_overrides:
              output:
                x264_preset: medium
            """)
        with ConfigOnDisk(campaign=campaign) as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertEqual(loaded.x264_preset, "medium")

    def test_there_is_a_sane_default(self):
        with ConfigOnDisk() as config_dir:
            loaded = load_config("test-show", config_dir=config_dir)
        self.assertTrue(loaded.x264_preset)
