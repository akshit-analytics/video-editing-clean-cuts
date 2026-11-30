# clean-cuts

A Claude Code skill for cutting talking-head video without clipped words, mid-sentence cuts or leftover retakes.

## Why

Claude never hears your video. It reads a transcript and the time stamp on each word, and both can be wrong. The transcript can drop repeats and "umms", and the time stamps can be off. So this skill makes Claude pick what to keep from the transcript, and place every cut on the real silence in the audio.

## Install

Clone this repo into your Claude Code skills folder, under the name `clean-cuts`:

```bash
mkdir -p ~/.claude/skills
git clone https://github.com/akshit-analytics/video-editing-clean-cuts.git ~/.claude/skills/clean-cuts
```

You also need:

- `ffmpeg` (with `ffprobe`)
- Python 3.9 or newer, with numpy: `pip install numpy`
- An ElevenLabs API key, set as `ELEVENLABS_API_KEY`. Transcription uses ElevenLabs Scribe, which is a paid API.

## Use

Open Claude Code in the folder with your raw clips and ask:

> Use the clean-cuts skill to edit take1.mov into a tight 60 second cut. Remove retakes and pauses.

Claude will transcribe the clip, write a cut list, test every cut against the audio, render, and check the result.

## What is inside

| File | What it does |
|---|---|
| `SKILL.md` | The rules Claude follows |
| `scripts/transcribe.py` | Word-level transcript, made in chunks of 12 s or less |
| `scripts/cut.py` | Places each cut on silence, adds fades, joins the segments |
| `scripts/check.py` | Transcribes the result again and compares it with the plan |

You can run the scripts yourself too. Each one prints its usage with `--help`.

## Limits

Made for one person speaking to camera. It is not tested on interviews, crosstalk or speech over music. It makes the cuts clean; it does not add captions, graphics or music.

## Licence

MIT. See `LICENSE`.
