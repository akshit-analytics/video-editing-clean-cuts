#!/usr/bin/env python3
"""Word-level transcript of a clip with ElevenLabs Scribe, made in short chunks.

A long clip sent in one piece can hide quick restarts: they come back as one word
that lasts 1 to 4 seconds. So the clip is split at silences into chunks of about
12 seconds or less, each chunk is transcribed, and the words are merged back.

usage: transcribe.py CLIP [--lang hi] [--max-chunk 12]
writes: CLIP.words.json  (every word with its index, start and end)
        CLIP.words.txt   (the same, one word per line, easy to read)
needs:  ffmpeg, numpy, and ELEVENLABS_API_KEY in the environment
"""
import argparse, io, json, os, subprocess, sys, time, urllib.request, uuid, wave
from concurrent.futures import ThreadPoolExecutor

import numpy as np

SR = 16000
URL = "https://api.elevenlabs.io/v1/speech-to-text"


def load_audio(path):
    """Mono 16 kHz samples of the clip's first audio track, as floats in -1..1."""
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", path, "-map", "0:a:0", "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"],
        capture_output=True,
    )
    if raw.returncode or not raw.stdout:
        sys.exit(f"ffmpeg could not read audio from {path}: {raw.stderr.decode()[:300]}")
    return np.frombuffer(raw.stdout, dtype=np.int16).astype(np.float32) / 32768


def split_at_silences(pcm, max_chunk=12.0, floor_db=-42.0, min_silence=0.35):
    """Chunk boundaries (start, end) in seconds. Every boundary is the middle of a silence."""
    hop = SR // 50  # 20 ms
    n = len(pcm) // hop
    db = np.array([20 * np.log10(np.sqrt(np.mean(pcm[i * hop:(i + 1) * hop] ** 2)) + 1e-9) for i in range(n)])
    quiet = db <= floor_db
    silences, i = [], 0
    while i < n:
        if quiet[i]:
            j = i
            while j < n and quiet[j]:
                j += 1
            if (j - i) * 0.02 >= min_silence:
                silences.append((i * 0.02, j * 0.02))
            i = j
        else:
            i += 1
    dur = len(pcm) / SR
    mids = [(a + b) / 2 for a, b in silences if a > 0.05 and b < dur - 0.05]
    cuts, last = [0.0], 0.0
    for k, m in enumerate(mids):
        nxt = mids[k + 1] if k + 1 < len(mids) else dur
        if nxt - last > max_chunk and m - last > 1.0:
            cuts.append(m)
            last = m
    cuts.append(dur)
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1) if cuts[i + 1] - cuts[i] > 0.3]


def wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(pcm, -1, 1) * 32767).astype(np.int16).tobytes())
    return buf.getvalue()


def scribe(pcm, key, lang=None, tries=3):
    """Send one chunk to Scribe and return its words (times relative to the chunk)."""
    fields = {"model_id": "scribe_v2", "timestamps_granularity": "word", "diarize": "false", "tag_audio_events": "false"}
    if lang:
        fields["language_code"] = lang
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="chunk.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode()
    body += wav_bytes(pcm) + f"\r\n--{boundary}--\r\n".encode()
    err = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(URL, data=body, headers={"xi-api-key": key, "Content-Type": f"multipart/form-data; boundary={boundary}"})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.load(r)
            return [w for w in data.get("words", []) if w.get("type") == "word"]
        except Exception as e:  # network error or an API error: wait and try again
            err = e
            time.sleep(2 * (attempt + 1))
    sys.exit(f"ElevenLabs Scribe failed after {tries} tries: {err}")


def transcribe(path, lang=None, max_chunk=12.0, key=None):
    key = key or os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        sys.exit("Set ELEVENLABS_API_KEY in the environment first.")
    pcm = load_audio(path)
    parts = split_at_silences(pcm, max_chunk)
    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(lambda p: scribe(pcm[int(p[0] * SR):int(p[1] * SR)], key, lang), parts))
    words = []
    for (a, _), chunk in zip(parts, results):
        for w in chunk:
            words.append({"i": len(words), "text": w["text"], "start": round(w["start"] + a, 3), "end": round(w["end"] + a, 3)})
    return {"clip": os.path.abspath(path), "duration": round(len(pcm) / SR, 3), "chunks": len(parts), "words": words}


def readable(t):
    """One word per line: index, start, end, text. A blank line marks a pause; LONG marks a suspicious word."""
    W, out = t["words"], ["# index  start    end      word        (blank line = pause of 0.35 s or more before the next word)"]
    for k, w in enumerate(W):
        long_word = "   <-- LONG, may hide a restart" if w["end"] - w["start"] > 0.9 else ""
        out.append(f'{w["i"]:5d}  {w["start"]:7.2f}  {w["end"]:7.2f}  {w["text"]}{long_word}')
        if k + 1 < len(W) and W[k + 1]["start"] - w["end"] >= 0.35:
            out.append(f'       ...pause {W[k + 1]["start"] - w["end"]:.2f} s')
            out.append("")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip")
    ap.add_argument("--lang", help="language code such as en or hi; leave out to let Scribe detect it")
    ap.add_argument("--max-chunk", type=float, default=12.0, help="longest chunk in seconds (default 12)")
    a = ap.parse_args()
    t = transcribe(a.clip, a.lang, a.max_chunk)
    json.dump(t, open(a.clip + ".words.json", "w"), ensure_ascii=False, indent=1)
    open(a.clip + ".words.txt", "w").write(readable(t))
    long_words = [(w["i"], w["text"], round(w["end"] - w["start"], 2)) for w in t["words"] if w["end"] - w["start"] > 0.9]
    print(f'{len(t["words"])} words from {t["chunks"]} chunks, {t["duration"]} s')
    print(f"wrote {a.clip}.words.json and {a.clip}.words.txt")
    if long_words:
        print("LONG words (over 0.9 s). Each may hide a restart, so check them before cutting near them:")
        for i, text, d in long_words:
            print(f"  word {i}: {text!r} lasts {d} s")
