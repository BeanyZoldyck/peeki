#!/usr/bin/env python3
"""Generate five budgeted Imagine companions from the ORIGINAL mascot.

Run: PYTHONPATH=. uv run python loops/04_page_companions.py
Resumes saved jobs, never retries a paid submission. Ledger reservations are
conservative ($0.10 per image + $0.20 per 5s lite video), not invoice totals.
Hard reservation ceiling: $3. No API key is saved in assets or the ledger.
"""

import base64
import json
import subprocess
import time
from pathlib import Path

import httpx
from PIL import Image

from peeki.config import Settings

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "loops" / "companions"
PUBLIC = ROOT / "frontend" / "public" / "media" / "companions"
LEDGER = OUT / "generation.json"
CAP = 3.0
POSES = {
    "sleeping": "Sleeping on its belly, body horizontal, head to the left resting on one paw. "
    "Eyes gently closed. The other arm hangs downward below its chin, as if draped over a ledge. "
    "No actual ledge: we add the ledge in the website. Full body, including hanging arm, visible.",
    "remembering": "Sitting with a small open dusty-pink scrapbook on its lap, looking down at "
    "the pages with a fond smile. One paw rests on a page. Full body visible.",
    "watching": "Standing on tiptoes with one paw above its eyes like a little lookout, "
    "looking slightly to the left, the other paw resting at its side. Full body visible.",
    "greeting": "Sitting comfortably, one paw raised in a small welcoming wave, "
    "head tilted a little, friendly closed-mouth smile. Full body visible.",
    "thinking": "Sitting with one paw against its cheek, eyes looking thoughtfully upward, "
    "a subtle curious closed-mouth smile. Full body visible.",
}
MOTIONS = {
    "sleeping": "Remain asleep with eyes CLOSED throughout. Tiny slow breathing in the belly, "
    "one subtle ear twitch. Hanging paw stays hanging. Never stand up or open the eyes.",
    "remembering": "Keep the same sitting pose and book. Slowly glance down across the pages, "
    "one tiny head tilt and a natural blink. No page turning, no writing, no large movements.",
    "watching": "Keep the lookout pose with paw above eyes. Very gently glance left and right, "
    "one natural blink. Never walk or lower the lookout paw.",
    "greeting": "Keep sitting in the same place. Give a tiny slow wave with the raised paw, "
    "blink naturally, make a small friendly head tilt.",
    "thinking": "Keep the thoughtful seated pose, paw against cheek. Eyes gently glance upward, "
    "one natural blink and a very small head tilt. No talking or walking.",
}
STYLE = (
    "Use the EXACT bear character from the supplied image, same flat 2D illustration, "
    "dark brown outlines, cream fur, pink ears and paw pads, white belly and red circular "
    "belly emblem. Do not redesign or add clothing. Small closed mouth, no teeth. "
    "Single bear, entire silhouette within the central 75 percent of a square canvas. "
    "BACKGROUND MUST BE perfectly flat solid bright chroma green #00FF00, edge to edge. "
    "No shadow, no floor, no scenery, no text, no lettering, no gradients. "
)


def uri(path):
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def save(ledger):
    temp = LEDGER.with_suffix(".tmp")
    temp.write_text(json.dumps(ledger, indent=2) + "\n")
    temp.replace(LEDGER)


def reserve(ledger, name, kind, amount):
    key = f"{name}:{kind}"
    if key in ledger["submissions"]:
        raise RuntimeError(f"{key} already submitted; refusing a paid retry")
    if ledger["reserved_usd"] + amount > CAP:
        raise RuntimeError("$3 budget cap reached")
    ledger["reserved_usd"] = round(ledger["reserved_usd"] + amount, 2)
    ledger["submissions"][key] = {"reserved_usd": amount, "status": "submitting"}
    save(ledger)  # Reserve BEFORE network I/O, including ambiguous timeouts.
    return ledger["submissions"][key]


def process(name):
    raw = OUT / f"{name}_raw.mp4"
    poster = OUT / f"{name}_pose.png"
    # Preserve source proportions and fur colors. Global green despill also
    # removes green from Peeki's cream fur, turning it pink; do not apply it.
    key = (
        "scale=480:480:force_original_aspect_ratio=decrease:flags=lanczos,"
        "pad=480:480:(ow-iw)/2:(oh-ih)/2:color=0x00ff00,setsar=1,"
        "format=rgba,colorkey=0x00ff00:0.24:0.08"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(poster),
            "-vf",
            key,
            "-frames:v",
            "1",
            str(PUBLIC / f"{name}.png"),
        ],
        check=True,
        capture_output=True,
    )
    filters = (
        f"[0:v]fps=20,{key},split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1:a=0,format=yuva420p[out]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(raw),
            "-filter_complex",
            filters,
            "-map",
            "[out]",
            "-an",
            "-c:v",
            "libvpx-vp9",
            "-pix_fmt",
            "yuva420p",
            "-auto-alt-ref",
            "0",
            "-crf",
            "34",
            "-b:v",
            "0",
            "-threads",
            "2",
            str(PUBLIC / f"{name}.webm"),
        ],
        check=True,
        capture_output=True,
    )
    print(f"Published {name}: transparent WebM + static PNG", flush=True)


def main():
    OUT.mkdir(exist_ok=True)
    PUBLIC.mkdir(parents=True, exist_ok=True)
    ledger = (
        json.loads(LEDGER.read_text())
        if LEDGER.exists()
        else {
            "cap_usd": CAP,
            "reserved_usd": 0,
            "submissions": {},
            "pricing_source": "https://docs.x.ai/developers/models",
            "published_video_usd_per_second": 0.02,
        }
    )
    # Flatten original transparent pixels onto the key background for reliable edits.
    original = Image.open(ROOT / "mascot.png").convert("RGBA")
    reference = Image.new("RGBA", original.size, "#00ff00")
    reference.alpha_composite(original)
    reference.convert("RGB").save(OUT / "original_reference.png")
    headers = {"Authorization": f"Bearer {Settings().xai_key}"}
    with httpx.Client(headers=headers, timeout=180) as api, httpx.Client(timeout=180) as download:
        for name, pose in POSES.items():
            path = OUT / f"{name}_pose.png"
            if path.exists():
                continue
            entry = reserve(ledger, name, "image", 0.10)
            response = api.post(
                "https://api.x.ai/v1/images/edits",
                json={
                    "model": "grok-imagine-image",
                    "prompt": STYLE + pose,
                    "image": {"url": uri(OUT / "original_reference.png"), "type": "image_url"},
                    "n": 1,
                    "aspect_ratio": "1:1",
                },
            )
            response.raise_for_status()
            data = response.json()["data"][0]
            if "b64_json" in data:
                path.write_bytes(base64.b64decode(data["b64_json"]))
            else:
                result = download.get(data["url"])
                result.raise_for_status()
                path.write_bytes(result.content)
            entry["status"] = "done"
            save(ledger)
            print(f"Pose {name} saved; reservation ${ledger['reserved_usd']:.2f}", flush=True)
        for name, motion in MOTIONS.items():
            if f"{name}:video" in ledger["submissions"]:
                continue
            entry = reserve(ledger, name, "video", 0.20)
            response = api.post(
                "https://api.x.ai/v1/videos/generations",
                json={
                    "model": "grok-imagine-video-1.5-lite",
                    "prompt": STYLE + motion + " Camera locked completely still. No pan, zoom, "
                    "cuts, lighting changes or background changes. Minimal slow idle motion only.",
                    "image": {"url": uri(OUT / f"{name}_pose.png")},
                    "duration": 5,
                    "aspect_ratio": "1:1",
                    "resolution": "480p",
                    "generate_audio": False,
                },
            )
            response.raise_for_status()
            entry.update(status="pending", request_id=response.json()["request_id"])
            save(ledger)
            print(f"Video {name} submitted", flush=True)
        deadline = time.monotonic() + 900
        pending = [n for n in MOTIONS if not (OUT / f"{n}_raw.mp4").exists()]
        while pending and time.monotonic() < deadline:
            for name in pending.copy():
                entry = ledger["submissions"][f"{name}:video"]
                response = api.get(f"https://api.x.ai/v1/videos/{entry['request_id']}")
                response.raise_for_status()
                data = response.json()
                status = data.get("status")
                if status == "done":
                    result = download.get(data["video"]["url"])
                    result.raise_for_status()
                    (OUT / f"{name}_raw.mp4").write_bytes(result.content)
                    entry["status"] = "done"
                    save(ledger)
                    pending.remove(name)
                    print(f"Video {name} downloaded", flush=True)
                elif status in {"failed", "expired"}:
                    entry["status"] = status
                    save(ledger)
                    raise RuntimeError(f"{name} {status}; no paid retry")
            if pending:
                time.sleep(10)
        if pending:
            raise TimeoutError("Saved request IDs can be resumed without generating again")
    for name in POSES:
        if not (PUBLIC / f"{name}.webm").exists():
            print(
                f"Withheld {name}: generation is not approval; manual all-frame review required",
                flush=True,
            )
    print(f"Done: conservative reservation ${ledger['reserved_usd']:.2f} / ${CAP:.2f}", flush=True)


if __name__ == "__main__":
    main()
