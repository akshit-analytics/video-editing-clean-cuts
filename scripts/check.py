#!/usr/bin/env python3
"""Check a finished cut: transcribe it again and compare with the words that were planned.

usage: check.py OUT.mp4 [--lang hi]
reads:  OUT.mp4.cuts.json (written by cut.py)
fails (exit code 1) if a 3-word phrase is heard more often than planned,
or if more than 5% of the planned words are missing or different.
needs:  ffmpeg, numpy, and ELEVENLABS_API_KEY in the environment
"""
import argparse, difflib, json, os, sys, unicodedata
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from transcribe import transcribe  # noqa: E402

# The same word can come back spelled differently between two passes. Add your language's variants here.
VARIANTS = {"वह": "वो", "यह": "ये", "पर": "पे"}


def norm(x):
    # keep letters, vowel signs and digits; drop punctuation
    x = "".join(c for c in x.lower() if unicodedata.category(c)[0] in "LMN")
    return VARIANTS.get(x, x)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video")
    ap.add_argument("--lang")
    ap.add_argument("--max-diff", type=float, default=5.0, help="largest share of planned words allowed to differ, in percent")
    a = ap.parse_args()

    cuts = json.load(open(a.video + ".cuts.json"))["segments"]
    planned = [w for w in (norm(t) for s in cuts for t in s["text"].split()) if w]
    heard = [w for w in (norm(x["text"]) for x in transcribe(a.video, a.lang)["words"]) if w]

    grams = lambda seq: Counter(tuple(seq[i:i + 3]) for i in range(len(seq) - 2))
    pg, hg = grams(planned), grams(heard)
    # A phrase that was never planned and shows up once is usually transcription noise at a join.
    # A phrase that was planned and is heard MORE often than planned is a repeated line.
    repeats = [" ".join(g) for g, n in hg.items() if pg.get(g, 0) >= 1 and n > pg[g]]

    sm = difflib.SequenceMatcher(None, planned, heard, autojunk=False)
    missing, changed = [], 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            missing.append(" ".join(planned[i1:i2]))
        if tag in ("delete", "replace"):
            changed += i2 - i1
    diff = 100 * changed / max(len(planned), 1)

    print(f"planned {len(planned)} words, heard {len(heard)}")
    print(f"repeated phrases: {repeats or 'none'}")
    print(f"planned words not heard: {missing or 'none'}")
    print(f"words that differ: {diff:.1f}% (limit {a.max_diff}%)")
    ok = not repeats and diff <= a.max_diff
    print("PASS" if ok else "FAIL: fix the cut list and render again")
    sys.exit(0 if ok else 1)
