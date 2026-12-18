# Content Rewards Toolkit

A Python toolkit for planning and producing short clips from video you have permission to use. It combines campaign rules, clip planning, caption formatting, FFmpeg rendering, and an optional YouTube upload step. The example roster starts empty and can be adapted for your own projects.

## Getting started

1. Use Python 3 to create a virtual environment and install `requirements.txt`.
2. Install FFmpeg and add it to your `PATH` when you are ready to render video. Set up Whisper and your own platform credentials only for the features you intend to use.
3. Use `config/campaigns/_template.yaml` as a starting point for a campaign. Add a corresponding entry to `config/roster.yaml` and use your own footage and campaign details.

```sh
python -m pip install -r requirements.txt
python scripts/build_clips.py --help
python scripts/build_clips.py --campaign YOUR_CAMPAIGN --plan-only
```

`--plan-only` checks the roster and clip plan. A rendering dry run can access configured source footage, but does not publish to YouTube.

## Tests and license

Install `pytest` and run `python -m pytest` from the repository root. See [LICENSE](LICENSE) for the MIT license.
