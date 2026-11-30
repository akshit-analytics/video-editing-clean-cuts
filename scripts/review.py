#!/usr/bin/env python3
"""Last check: let Gemini watch and listen to the finished video.

Claude cannot hear. The transcript check finds repeated or missing words, but not
a pop at a join, a jump in loudness, or a cut that looks wrong. Gemini takes the
picture and the sound together, so it can report those.

usage: review.py OUT.mp4 [--model gemini-3.7-flash]
prints: a list of problems with timestamps, or "none" for each category
needs:  GEMINI_API_KEY in the environment (standard library only)

Gemini is a second opinion, not a judge. It can mishear words and invent problems.
Verify every item it reports against the transcript and the cut report before acting.
"""
import argparse, json, mimetypes, os, sys, time, urllib.error, urllib.request

API = "https://generativelanguage.googleapis.com"

QUESTION = """You are a strict video editor reviewing a finished talking-head edit. Watch and listen to the whole video.
List ONLY concrete problems, each with an MM:SS timestamp and the words spoken there. Do not invent issues.
Answer under these five headings, and write "none" under a heading that has no problems:
1. Repeated lines: a sentence or phrase said twice in a row, or a leftover retake.
2. Clipped words: a word cut off at its start or end, or a cut in the middle of a sentence.
3. Sound at the joins: clicks, pops, or a sudden change in loudness or room tone.
4. Picture at the joins: a jump that looks wrong, such as a frozen frame, a flash, or the speaker jumping mid-gesture.
5. Anything else that would make a viewer notice the edit."""


def call(method, url, key, data=None, headers=None, timeout=600):
    req = urllib.request.Request(url, data=data, method=method, headers={"x-goog-api-key": key, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.headers, r.read()
    except urllib.error.HTTPError as e:
        sys.exit(f"Gemini API error {e.code}: {e.read().decode(errors='replace')[:400]}")
    except urllib.error.URLError as e:
        sys.exit(f"Could not reach the Gemini API: {e.reason}")


def upload(path, key, max_wait=600):
    size = os.path.getsize(path)
    mime = mimetypes.guess_type(path)[0] or "video/mp4"
    headers, _ = call("POST", f"{API}/upload/v1beta/files", key,
                      data=json.dumps({"file": {"display_name": "clean-cuts-review"}}).encode(),
                      headers={"X-Goog-Upload-Protocol": "resumable", "X-Goog-Upload-Command": "start",
                               "X-Goog-Upload-Header-Content-Length": str(size),
                               "X-Goog-Upload-Header-Content-Type": mime, "Content-Type": "application/json"})
    session = headers.get("X-Goog-Upload-URL")
    if not session:
        sys.exit("Gemini did not return an upload address.")
    with open(path, "rb") as f:
        _, body = call("POST", session, key, data=f.read(),
                       headers={"X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize", "Content-Length": str(size)})
    info = json.loads(body)["file"]
    waited = 0
    while info.get("state") == "PROCESSING":  # stop after max_wait; never loop forever
        if waited >= max_wait:
            sys.exit("Gemini was still processing the video after 10 minutes. Try again later.")
        time.sleep(3)
        waited += 3
        _, body = call("GET", f"{API}/v1beta/{info['name']}", key)
        info = json.loads(body)
    if info.get("state") != "ACTIVE":
        sys.exit(f"Gemini could not process the video (state: {info.get('state')}).")
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video")
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.7-flash"))
    ap.add_argument("--keep", action="store_true", help="do not delete the uploaded copy from Gemini afterwards")
    a = ap.parse_args()
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        sys.exit("Set GEMINI_API_KEY in the environment first.")

    info = upload(a.video, key)
    payload = {"contents": [{"parts": [{"file_data": {"mime_type": info["mimeType"], "file_uri": info["uri"]}}, {"text": QUESTION}]}]}
    _, body = call("POST", f"{API}/v1beta/models/{a.model}:generateContent", key,
                   data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    if not a.keep:  # remove the uploaded copy; Gemini also deletes uploads on its own after 48 hours
        call("DELETE", f"{API}/v1beta/{info['name']}", key)
    data = json.loads(body)
    try:
        print("".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip())
    except (KeyError, IndexError):
        sys.exit(f"Gemini returned no review: {json.dumps(data)[:400]}")
    print("\nVerify each item above before acting on it. Gemini can mishear words and invent problems.")
