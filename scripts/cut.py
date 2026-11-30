#!/usr/bin/env python3
"""Cut and join segments of talking-head clips, with every cut placed on the audio.

The cut list names each segment by word index (from transcribe.py), never by time.
For each segment this script finds the real silence next to the first and last
word and cuts there, adds short fades, aligns every cut to a whole frame, and
joins the segments.

usage: cut.py CUTLIST.json -o OUT.mp4 [--dry] [--allow-loud] [--fps 30] [--scale 1080:1920]

CUTLIST.json is a list of segments, in the order they should play:
  [{"clip": "take1.mov", "first": 12, "last": 40, "why": "hook, second take, complete"},
   {"clip": "take1.mov", "first": 55, "last": 91, "why": "explains the problem"}]
Each clip needs its transcript next to it (take1.mov.words.json).

writes: OUT.mp4 and OUT.mp4.cuts.json (where each cut landed and how loud it was there)
needs:  ffmpeg, ffprobe, numpy
"""
import argparse, json, os, subprocess, sys, tempfile
from fractions import Fraction

import numpy as np

SR = 16000
LEAD_WINDOW = 0.22   # look this far before the first word for the quietest spot
QUIET_SLICE = 0.02   # the start cut goes in the quietest 20 ms
SILENCE_DB = -42.0   # the end cut needs audio below this...
SILENCE_LEN = 0.18   # ...for this long
INTO_SILENCE = 0.08  # then the cut goes this far into that silence
CHECK_DB = -40.0     # a cut louder than this is flagged
FADE_IN, FADE_OUT = 0.015, 0.02

_pcm, _words = {}, {}


def pcm(clip):
    if clip not in _pcm:
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", clip, "-map", "0:a:0", "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"], capture_output=True)
        if raw.returncode or not raw.stdout:
            sys.exit(f"ffmpeg could not read audio from {clip}")
        _pcm[clip] = np.frombuffer(raw.stdout, dtype=np.int16).astype(np.float32) / 32768
    return _pcm[clip]


def words(clip):
    if clip not in _words:
        p = clip + ".words.json"
        if not os.path.exists(p):
            sys.exit(f"No transcript for {clip}. Run transcribe.py on it first.")
        _words[clip] = json.load(open(p))["words"]
    return _words[clip]


def rms(clip, t0, t1):
    a = pcm(clip)[int(max(t0, 0) * SR):int(max(t1, 0) * SR)]
    return float(20 * np.log10(np.sqrt(np.mean(a * a)) + 1e-9)) if len(a) else -99.0


def quietest(clip, lo, hi):
    """Centre and level of the quietest 20 ms slice between lo and hi."""
    best, t = (0.0, lo), lo
    while t + QUIET_SLICE <= hi + 1e-6:
        r = rms(clip, t, t + QUIET_SLICE)
        if r < best[0]:
            best = (r, t + QUIET_SLICE / 2)
        t += 0.005
    return best[1], best[0]


def snap(clip, i, j):
    """Start and end time for words i..j, placed on the audio and not on the timestamps."""
    W = words(clip)
    prev_end = W[i - 1]["end"] if i else 0.0
    lo = max(prev_end, W[i]["start"] - LEAD_WINDOW)
    if W[i]["start"] - lo > QUIET_SLICE:
        start, start_db = quietest(clip, lo, W[i]["start"] + 0.005)
    else:  # the previous word ends right before this one: no room to search
        start = (lo + W[i]["start"]) / 2
        start_db = rms(clip, lo, W[i]["start"] + 0.02)
    # End: a transcript often stretches the last word over the pause after it, or ends it early.
    # Scan from inside the last word until the audio really goes quiet.
    nxt = W[j + 1]["start"] if j + 1 < len(W) else len(pcm(clip)) / SR
    t, end = W[j]["start"] + 0.08, None
    while t < nxt:
        if rms(clip, t, t + SILENCE_LEN) < SILENCE_DB and rms(clip, t, t + 0.05) < SILENCE_DB:
            end = t + INTO_SILENCE
            break
        t += 0.01
    if end is None:  # no real silence before the next word: take the quietest spot there is
        end, _ = quietest(clip, W[j]["end"] - 0.01, nxt)
    end = min(end, nxt - 0.01)
    return start, end, start_db, rms(clip, end - 0.03, end + 0.03)


def probe_fps(clip):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", clip], capture_output=True, text=True).stdout.strip()
    return Fraction(out.split(",")[0]) if out else Fraction(30)


def plan(cutlist, fps):
    out = []
    for k, s in enumerate(cutlist):
        clip, i, j = s["clip"], int(s["first"]), int(s["last"])
        W = words(clip)
        if not (0 <= i <= j < len(W)):
            sys.exit(f"Segment {k}: words {i}..{j} are outside the transcript of {clip} (0..{len(W) - 1}).")
        a, b, da, db = snap(clip, i, j)
        last = k == len(cutlist) - 1
        if last:
            b = min(b + 0.05, len(pcm(clip)) / SR)
        frames = max(1, round((b - a) * fps))
        b = a + float(frames / fps)
        flags = []
        if da > CHECK_DB:
            flags.append(f"start is loud ({da:.1f} dB)")
        if db > CHECK_DB and not last:
            flags.append(f"end is loud ({db:.1f} dB)")
        long_words = [f'{w["text"]}@{w["start"]:.1f}' for w in W[i:j] if w["end"] - w["start"] > 0.9]
        if long_words:
            flags.append("long word inside: " + ", ".join(long_words))
        out.append({"clip": clip, "first": i, "last": j, "start": round(a, 3), "end": round(b, 4), "frames": frames,
                    "start_db": round(da, 1), "end_db": round(db, 1), "word_start": W[i]["start"], "word_end": W[j]["end"],
                    "why": s.get("why", ""), "flags": flags, "text": " ".join(w["text"] for w in W[i:j + 1])})
    return out


def render(segments, out, fps, scale):
    tmp = tempfile.mkdtemp(prefix="cleancuts_")
    files = []
    for k, s in enumerate(segments):
        d = float(s["frames"] / fps)
        p = os.path.join(tmp, f"{k:03d}.mov")
        vf = (f"scale={scale}," if scale else "") + f"fps={fps}"
        af = f"afade=t=in:d={FADE_IN},afade=t=out:st={d - FADE_OUT:.4f}:d={FADE_OUT},apad,atrim=0:{d:.6f}"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f'{s["start"]:.3f}', "-t", f"{d + 0.2:.3f}", "-i", s["clip"],
                        "-map", "0:v:0", "-map", "0:a:0", "-vf", vf, "-frames:v", str(s["frames"]),
                        "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
                        "-af", af, "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", p], check=True)
        files.append(p)
    lst = os.path.join(tmp, "list.txt")
    open(lst, "w").write("".join(f"file '{f}'\n" for f in files))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out], check=True)
    for f in files + [lst]:
        os.remove(f)
    os.rmdir(tmp)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cutlist")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--dry", action="store_true", help="only report where the cuts would land; render nothing")
    ap.add_argument("--allow-loud", action="store_true", help="render even if a cut is flagged as loud")
    ap.add_argument("--fps", help="output frame rate (default: the first clip's)")
    ap.add_argument("--scale", help="output size as W:H, for example 1080:1920 (default: keep the source size)")
    a = ap.parse_args()

    cutlist = json.load(open(a.cutlist))
    base = os.path.dirname(os.path.abspath(a.cutlist))
    for s in cutlist:
        if not os.path.isabs(s["clip"]):
            s["clip"] = os.path.join(base, s["clip"])
    fps = Fraction(a.fps) if a.fps else probe_fps(cutlist[0]["clip"])
    segments = plan(cutlist, fps)

    total, loud = 0.0, 0
    for k, s in enumerate(segments):
        total += s["end"] - s["start"]
        loud += sum("loud" in f for f in s["flags"])
        note = ("   CHECK: " + "; ".join(s["flags"])) if s["flags"] else ""
        print(f'{k:2d}  {os.path.basename(s["clip"])}  {s["start"]:8.2f} to {s["end"]:8.2f}  ({s["end"] - s["start"]:5.2f} s)  '
              f'cut level {s["start_db"]:6.1f} / {s["end_db"]:6.1f} dB   moved {s["start"] - s["word_start"]:+.2f} / {s["end"] - s["word_end"]:+.2f} s{note}')
    edges = 2 * len(segments) - 1
    print(f"{len(segments)} segments, {total:.1f} s. Cuts in silence: {edges - loud} of {edges} (the very end of the video is not counted).")
    json.dump({"fps": str(fps), "segments": segments}, open(a.out + ".cuts.json", "w"), ensure_ascii=False, indent=1)

    if a.dry:
        sys.exit(0)
    if loud and not a.allow_loud:
        sys.exit("Nothing rendered: a cut is in sound. Move that segment's first or last word to a real pause, "
                 "or pass --allow-loud if you checked it and accept it.")
    render(segments, a.out, fps, a.scale)
    print("wrote", a.out)
