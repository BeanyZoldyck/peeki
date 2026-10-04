"""One controlled retry. Preparation/review are free; generation reserves $0.80.

PYTHONPATH=. uv run python loops/05_verify_companions.py prepare|generate|review
Never publishes automatically. Uses the original PNG, aspect-preserving padding,
fixed first/last frames, and all-frame geometry checks. No paid retry on failure.
"""

import argparse
import base64
import importlib.util
import json
import subprocess
import time
from pathlib import Path

import httpx
from PIL import Image, ImageDraw

from peeki.config import Settings

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "loops/companions/retry"
PUBLIC = ROOT / "frontend/public/media/companions"
SCENES = ("sleeping", "remembering")


def padded(sprite, horizontal=False):
    sprite = sprite.crop(sprite.getbbox())
    sprite.thumbnail((380, 300) if horizontal else (300, 360), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (480, 480))
    canvas.alpha_composite(sprite, ((480 - sprite.width) // 2, (480 - sprite.height) // 2))
    return canvas


def prepare():
    OUT.mkdir(parents=True, exist_ok=True)
    original = Image.open(ROOT / "mascot.png").convert("RGBA")
    sleeping = original.copy()
    draw = ImageDraw.Draw(sleeping)
    fur = original.getpixel((108, 125))
    for box in [(89, 134, 120, 166), (184, 132, 216, 165)]:
        draw.ellipse(box, fill=fur)
        x, y, _, _ = box
        draw.arc((x + 4, y + 3, x + 27, y + 20), 10, 170, fill="#624531", width=4)
    sleeping = padded(sleeping.rotate(90, expand=True), horizontal=True)
    reading = original.copy()
    draw = ImageDraw.Draw(reading)
    draw.polygon(
        [(77, 271), (147, 282), (218, 271), (211, 310), (147, 318), (84, 310)],
        fill="#d3a1aa",
        outline="#624531",
        width=3,
    )
    draw.line([(147, 282), (147, 318)], fill="#624531", width=3)
    draw.line([(83, 276), (141, 286)], fill="#fff4da", width=4)
    draw.line([(154, 286), (212, 276)], fill="#fff4da", width=4)
    poses = {"sleeping": sleeping, "remembering": padded(reading)}
    for scene in ("watching", "greeting", "thinking"):
        poses[scene] = padded(original.copy())
    for scene, pose in poses.items():
        # Public fallback contains only original mascot pixels + simple flat props.
        pose.save(PUBLIC / f"{scene}.png")
        key = Image.new("RGBA", (480, 480), "#00ff00")
        key.alpha_composite(pose)
        key.convert("RGB").save(OUT / f"{scene}_pose.png")
    sheet = Image.new("RGB", (480 * 2, 520), "#faf8f5")
    for i, scene in enumerate(SCENES):
        sheet.paste(poses[scene], (i * 480, 25), poses[scene])
        ImageDraw.Draw(sheet).text((i * 480 + 10, 8), scene, fill="#51433e")
    sheet.save(OUT / "poses.png")


def budget_module():
    spec = importlib.util.spec_from_file_location("budget", ROOT / "loops/04_page_companions.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def generate():
    budget = budget_module()
    ledger = json.loads(budget.LEDGER.read_text())
    headers = {"Authorization": f"Bearer {Settings().xai_key}"}
    with httpx.Client(headers=headers, timeout=180) as api, httpx.Client(timeout=180) as download:
        for scene in SCENES:
            key = f"{scene}-verified-attempt:video"
            if key in ledger["submissions"]:
                continue
            entry = budget.reserve(ledger, f"{scene}-verified-attempt", "video", 0.40)
            uri = (
                "data:image/png;base64,"
                + base64.b64encode((OUT / f"{scene}_pose.png").read_bytes()).decode()
            )
            response = api.post(
                "https://api.x.ai/v1/videos/generations",
                json={
                    "model": "grok-imagine-video-1.5",
                    "image": {"url": uri},
                    "last_frame": {"url": uri},
                    "duration": 3,
                    "resolution": "480p",
                    "generate_audio": False,
                    "prompt": "Animate this EXACT flat 2D sprite very minimally. Keep the exact "
                    "same silhouette, limb lengths, two ears, two arms, two feet, face and belly "
                    "emblem. No new anatomy. Absolute locked camera, no zoom, no scaling, no "
                    "translation, no perspective change, no rotation, no color changes. Solid "
                    "chroma green background remains identical. "
                    + (
                        "Eyes remain closed. Only imperceptibly gentle breathing, maximum 1 pixel "
                        "movement. All limbs remain completely still."
                        if scene == "sleeping"
                        else "Only one gentle blink. Bear and book remain completely still, identical "
                        "size throughout. Do not move hands or turn pages."
                    ),
                },
            )
            response.raise_for_status()
            entry.update(status="pending", request_id=response.json()["request_id"])
            budget.save(ledger)
            print(f"Submitted {scene}: single 3s pinned-endpoint attempt", flush=True)
        deadline = time.monotonic() + 900
        pending = [s for s in SCENES if not (OUT / f"{s}_raw.mp4").exists()]
        while pending and time.monotonic() < deadline:
            for scene in pending.copy():
                entry = ledger["submissions"][f"{scene}-verified-attempt:video"]
                result = api.get(f"https://api.x.ai/v1/videos/{entry['request_id']}")
                result.raise_for_status()
                data = result.json()
                if data.get("status") == "done":
                    response = download.get(data["video"]["url"])
                    response.raise_for_status()
                    (OUT / f"{scene}_raw.mp4").write_bytes(response.content)
                    entry["status"] = "done"
                    budget.save(ledger)
                    pending.remove(scene)
                    print(f"Downloaded {scene}; awaiting manual quality review", flush=True)
                elif data.get("status") in {"failed", "expired"}:
                    entry["status"] = data["status"]
                    budget.save(ledger)
                    raise RuntimeError(f"{scene} failed; STOP, no paid retry")
            if pending:
                time.sleep(10)
        if pending:
            raise TimeoutError("Stop: submitted request IDs saved, no paid retry")


def foreground(image):
    # Test original green-screen frames, not a resized or stabilized derivative.
    rgb = image.convert("RGB")
    mask = Image.new("L", image.size)
    mask.putdata([0 if g > r + 35 and g > b + 35 else 255 for r, g, b in rgb.getdata()])
    return mask.getbbox()


def review():
    report = {}
    for scene in SCENES:
        folder = OUT / scene
        folder.mkdir(exist_ok=True)
        raw = OUT / f"{scene}_raw.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(raw), str(folder / "%03d.png")], check=True
        )
        paths = sorted(folder.glob("*.png"))
        sizes = []
        boxes = []
        for path in paths:
            image = Image.open(path)
            sizes.append(image.size)
            boxes.append(foreground(image))
        widths = [b[2] - b[0] for b in boxes]
        heights = [b[3] - b[1] for b in boxes]
        width_drift = max(widths) / min(widths) - 1
        height_drift = max(heights) / min(heights) - 1
        report[scene] = {
            "frames": len(paths),
            "dimensions": sizes[0],
            "width_drift": width_drift,
            "height_drift": height_drift,
            "geometry_pass": width_drift <= 0.01 and height_drift <= 0.01,
            "visual_review": "pending; geometry alone cannot verify anatomy",
        }
        # Every frame in a contact sheet; inspect full-resolution frames if ambiguous.
        sheet = Image.new("RGB", (10 * 160, ((len(paths) + 9) // 10) * 180), "#faf8f5")
        draw = ImageDraw.Draw(sheet)
        for index, path in enumerate(paths):
            image = Image.open(path).convert("RGB")
            image.thumbnail((156, 156), Image.Resampling.LANCZOS)
            x, y = index % 10 * 160, index // 10 * 180
            sheet.paste(image, (x, y + 20))
            draw.text((x + 4, y + 3), f"Frame {index + 1}", fill="#51433e")
        sheet.save(OUT / f"{scene}_all_frames.png")
        print(scene, json.dumps(report[scene]), flush=True)
    (OUT / "quality.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["prepare", "generate", "review"])
    args = parser.parse_args()
    {"prepare": prepare, "generate": generate, "review": review}[args.stage]()
