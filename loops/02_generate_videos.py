#!/usr/bin/env python3
"""Step 2: animate the 9:16 frame into two 7s silent clips.

Uses grok-imagine-video-1.5-lite (image-to-video). Both clips keep the
mouth closed, blink and nod, and hold the camera perfectly still.
"""
import base64
import json
import os
import pathlib
import time

import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "loops"
FRAME = OUT / "frame_9x16.png"
KEY = os.environ["XAI_API_KEY"]
API = "https://api.x.ai/v1/videos/generations"

COMMON = (
    "Camera is completely locked off and still: absolutely no zoom, no pan, no "
    "shake, no camera movement. The character stays centered, same size, same "
    "position. Its mouth stays closed the entire time: a small simple closed "
    "cartoon mouth, no teeth, no tongue, no open jaw, no lip movement. It blinks "
    "naturally. Flat cartoon art style, plain off-white background."
)

JOBS = {
    "talking": (
        "Animate this cartoon bear as if it is the one talking: lively, friendly "
        "head motion — small quick nods, head bobs and gentle tilts, animated and "
        "engaged. " + COMMON
    ),
    "listening": (
        "Animate this cartoon bear as if it is attentively listening: calm, gentle "
        "slow nods, an occasional small head tilt, patient and warm. " + COMMON
    ),
}


def start(name: str, prompt: str, data_uri: str) -> str:
    payload = {
        "model": "grok-imagine-video-1.5-lite",
        "prompt": prompt,
        "image": {"url": data_uri},
        "duration": 7,
        "aspect_ratio": "9:16",
        "resolution": "720p",
        "generate_audio": False,
    }
    r = requests.post(
        API,
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
        json=payload,
        timeout=120,
    )
    print(name, "start ->", r.status_code, r.text[:400], flush=True)
    r.raise_for_status()
    return r.json()["request_id"]


def poll(rid: str) -> str:
    while True:
        r = requests.get(
            f"https://api.x.ai/v1/videos/{rid}",
            headers={"Authorization": f"Bearer {KEY}"},
            timeout=60,
        )
        j = r.json()
        st = j.get("status")
        if st == "done":
            return j["video"]["url"]
        if st in ("failed", "expired"):
            raise RuntimeError(f"{rid} {st}: {json.dumps(j)[:500]}")
        time.sleep(5)


def main() -> None:
    data_uri = "data:image/png;base64," + base64.b64encode(FRAME.read_bytes()).decode()
    ids = {name: start(name, prompt, data_uri) for name, prompt in JOBS.items()}
    print("request ids", ids, flush=True)
    urls = {}
    pending = dict(ids)
    while pending:
        done = []
        for name, rid in pending.items():
            r = requests.get(
                f"https://api.x.ai/v1/videos/{rid}",
                headers={"Authorization": f"Bearer {KEY}"},
                timeout=60,
            ).json()
            st = r.get("status")
            print(f"  {name}: {st}", flush=True)
            if st == "done":
                urls[name] = r["video"]["url"]
                done.append(name)
            elif st in ("failed", "expired"):
                raise RuntimeError(f"{name} {st}: {json.dumps(r)[:500]}")
        for n in done:
            pending.pop(n)
        if pending:
            time.sleep(8)
    for name, url in urls.items():
        raw = requests.get(url, timeout=300).content
        dest = OUT / f"{name}_raw.mp4"
        dest.write_bytes(raw)
        print("saved", dest, len(raw), "bytes", flush=True)


if __name__ == "__main__":
    main()
