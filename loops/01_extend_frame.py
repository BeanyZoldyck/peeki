#!/usr/bin/env python3
"""Step 1: extend mascot.png into a 9:16 frame with grok-imagine-image-2.0.

Keeps the character identical; only pads the frame to a tall 9:16 portrait
and guarantees the mouth is closed.
"""
import base64
import json
import os
import pathlib
import time

import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "loops"
SRC = ROOT / "mascot.png"
API = "https://api.x.ai/v1/images/edits"

KEY = os.environ["XAI_API_KEY"]

PROMPT = (
    "Extend this exact image into a tall vertical 9:16 portrait frame. "
    "Keep the same cartoon bear character completely unchanged: identical face, "
    "identical pose, identical colors, identical thick brown outline and flat "
    "cartoon art style, identical red chest button. Do not redraw or restyle the "
    "character. Center it and add matching plain flat off-white background above "
    "and below it so the frame becomes 9:16. "
    "The character's mouth must stay closed: a small simple closed mouth, no teeth, "
    "no tongue, no open jaw. Keep both eyes open and the expression neutral and cute. "
    "No text, no watermark, no extra objects."
)


def main() -> None:
    data = base64.b64encode(SRC.read_bytes()).decode()
    payload = {
        "model": "grok-imagine-image-2.0",
        "prompt": PROMPT,
        "image": {"url": f"data:image/png;base64,{data}", "type": "image_url"},
        "aspect_ratio": "9:16",
        "resolution": "2k",
        "response_format": "b64_json",
        "n": 1,
    }
    print("requesting 9:16 edit ...", flush=True)
    r = requests.post(
        API,
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
        json=payload,
        timeout=300,
    )
    print("status", r.status_code, flush=True)
    if r.status_code != 200:
        print(r.text[:2000])
        raise SystemExit(1)
    j = r.json()
    item = j["data"][0]
    if item.get("b64_json"):
        raw = base64.b64decode(item["b64_json"])
    else:
        raw = requests.get(item["url"], timeout=120).content
    dest = OUT / "frame_9x16.png"
    dest.write_bytes(raw)
    print("saved", dest, len(raw), "bytes", flush=True)
    print("cost_ticks", j.get("usage", {}).get("cost_in_usd_ticks"), flush=True)


if __name__ == "__main__":
    main()
