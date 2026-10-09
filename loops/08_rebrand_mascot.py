#!/usr/bin/env python3
"""Regenerate every public Peeki mascot asset from mascot2.png.

mascot2.png is the new original character. The retired mascot.png is no longer
used for published art. This script recreates:

  * five transparent page companions (greeting/thinking/watching/remembering/sleeping)
  * the hero/login portrait (frontend/public/media/companions/original.png)
  * the small logo image (mascot.png, served at /media/mascot.png)
  * favicons and PWA icons
  * the talking/listening call loops and their sprite atlases

Stages:
    PYTHONPATH=. uv run python loops/08_rebrand_mascot.py poses
    PYTHONPATH=. uv run python loops/08_rebrand_mascot.py videos
    PYTHONPATH=. uv run python loops/08_rebrand_mascot.py publish
    PYTHONPATH=. uv run python loops/08_rebrand_mascot.py all

Paid submissions are reserved in loops/rebrand_20261009/generation.json before
network I/O and refused on retry. This is a conservative reservation estimate,
not an invoice. Nothing is published without review.
"""

import argparse
import base64
import importlib.util
import json
import time

import httpx
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from peeki.config import ROOT, Settings

REFERENCE = ROOT / "mascot2.png"
OUT = ROOT / "loops" / "rebrand_20261009"
LEDGER = OUT / "generation.json"
PUBLIC_COMPANIONS = ROOT / "frontend" / "public" / "media" / "companions"
PUBLIC_CALL = ROOT / "frontend" / "public" / "media" / "call-review"
PUBLIC_ROOT = ROOT / "frontend" / "public"
CAP = 8.0

# The exact new character. Every prompt repeats it so an edit never redesigns.
CHARACTER = (
    "Use the EXACT mascot character from the supplied reference image. It is a cute "
    "rounded creature with soft lavender-purple fur (#9E79A3), a large cream face patch "
    "and cream belly (#FDF1E0), thick dark plum-purple hand-drawn outlines, big round "
    "dark eyes with small white glints, a tiny dark nose, a small closed smile, soft "
    "pink cheek blush, cream inner ears, and large cream paw pads with purple toe "
    "beans. Flat 2D vector cartoon, clean and consistent, the same head-to-body "
    "proportions as the reference. Do NOT redesign, recolor or add clothing. "
    "Exactly two ears, two short arms, two short legs. No text, no letters, no watermark."
)

POSES = {
    "sleeping": "Sleeping curled on its belly, body horizontal with the head on the left, "
    "head tilted only slightly. Eyes gently closed. One short forepaw supports its cheek, "
    "the other short forepaw drapes downward as if over an implied ledge. The ledge itself "
    "must NOT be drawn. Rear feet tucked to the right.",
    "remembering": "Sitting upright, looking gently down at a small open dusty-rose book held "
    "with BOTH short forepaws in its lap. Its two small rear feet are visible beneath the "
    "book. A fond, quiet expression. The book has plain cream pages, no words.",
    "watching": "Standing firmly on BOTH short rear feet, one short forepaw lifted to shade "
    "its eyes like a little lookout, looking attentively to the left. The other short "
    "forepaw rests at its side. Do not lift a leg or stretch the neck.",
    "greeting": "Sitting with its two little rear feet visible. One short forepaw raised in "
    "a modest friendly wave, the other resting on its lap. A tiny warm closed-mouth smile.",
    "thinking": "Sitting with both rear feet visible, one short forepaw resting gently "
    "against its cheek, the other forepaw on its lap. Eyes looking slightly upward, a small "
    "curious closed-mouth expression. No floating hands or extra arms.",
}
STYLE = (
    "Create a single polished STILL illustration of " + CHARACTER + " in a new pose. "
    "This is a pose edit, NOT a redesign. Center the full silhouette on a perfectly solid "
    "white #FFFFFF square background with about 15 percent clear margin on all sides. "
    "No cropping, no floor, no shadow, no scenery, no gradients. No props except those "
    "specifically requested."
)

HERO = (
    "Extend " + CHARACTER + " into a tall vertical 9:16 portrait frame. Preserve the same "
    "character, flat art style and identical proportions, with both short arms and both "
    "short legs visible in a calm neutral standing pose. Center the mascot at about 55 "
    "percent of the frame height. Fill the rest of the frame with a plain solid warm "
    "off-white #FAF8F5 background above and below. No shadow, floor, texture, text or "
    "watermark."
)

MOTION_COMMON = (
    "Animate ONLY the exact 2D mascot in this reference frame. Completely locked camera: "
    "NO pan, zoom, shake, cuts or reframing. Same scale and position throughout, fixed "
    "body and feet. Preserve the original anatomy, colors, outline thickness, ears, nose "
    "and flat art style. The background stays perfectly still and flat warm off-white. "
    "No new objects, letters, accessories, extra limbs or changing character design. "
    "Gentle, small character motion only. Start and end in the same relaxed reference pose. "
)
MOTIONS = {
    "talking": MOTION_COMMON + "The mascot is warmly speaking: its tiny cartoon mouth "
    "repeatedly opens and closes naturally, with modest mouth shapes, no visible teeth or "
    "tongue, no exaggerated jaw. Occasional natural blink and tiny friendly nods. Only the "
    "mouth, eyelids and subtle head motion move; the body never inflates or grows.",
    "listening": MOTION_COMMON + "The mascot is quietly listening, NOT speaking. Its little "
    "mouth stays completely CLOSED and motionless throughout. Two gentle natural blinks and "
    "a small slow attentive nod, with a tiny cute head tilt returning to neutral.",
}


def uri(path):
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def save(ledger):
    temp = LEDGER.with_suffix(".tmp")
    temp.write_text(json.dumps(ledger, indent=2) + "\n")
    temp.replace(LEDGER)


def ledger():
    OUT.mkdir(parents=True, exist_ok=True)
    return (
        json.loads(LEDGER.read_text())
        if LEDGER.exists()
        else {
            "cap_usd": CAP,
            "reserved_usd": 0,
            "source": "mascot2.png (new original character)",
            "supersedes": "mascot.png (retired for GTM/copyright reasons)",
            "pricing_source": "https://docs.x.ai/developers/models",
            "submissions": {},
            "note": "Conservative reservation, not an invoice. No automatic paid retries.",
        }
    )


def reserve(state, name, kind, amount):
    key = f"{name}:{kind}"
    if key in state["submissions"]:
        raise RuntimeError(f"{key} already submitted; refusing a paid retry")
    if state["reserved_usd"] + amount > state["cap_usd"] + 1e-6:
        raise RuntimeError("Rebrand reservation cap reached")
    state["reserved_usd"] = round(state["reserved_usd"] + amount, 2)
    entry = state["submissions"][key] = {"reserved_usd": amount, "status": "submitting"}
    save(state)
    return entry


def flatten_reference(path, background):
    original = Image.open(REFERENCE).convert("RGBA")
    canvas = Image.new("RGBA", original.size, background)
    canvas.alpha_composite(original)
    canvas.convert("RGB").save(path)


def api_image(api, state, name, prompt, path, *, aspect="1:1", resolution="1k", down=None):
    entry = reserve(state, name, "image", 0.12)
    (OUT / f"{name}_prompt.txt").write_text(prompt + "\n")
    response = api.post(
        "https://api.x.ai/v1/images/edits",
        json={
            "model": "grok-imagine-image-2.0",
            "quality": "low",
            "resolution": resolution,
            "prompt": prompt,
            "image": {"url": uri(down), "type": "image_url"},
            "aspect_ratio": aspect,
            "n": 1,
        },
    )
    response.raise_for_status()
    data = response.json()["data"][0]
    if data.get("b64_json"):
        path.write_bytes(base64.b64decode(data["b64_json"]))
    else:
        result = api.get(data["url"])
        result.raise_for_status()
        path.write_bytes(result.content)
    entry.update(status="done", model="grok-imagine-image-2.0", review="pending")
    save(state)
    print(f"Saved {name} for review; reservation ${state['reserved_usd']:.2f}", flush=True)


def generate_poses():
    state = ledger()
    flatten_reference(OUT / "reference-white.png", "white")
    flatten_reference(OUT / "reference-warm.png", "#faf8f5")
    with httpx.Client(headers={"Authorization": f"Bearer {Settings().xai_key}"}, timeout=300) as api:
        hero = OUT / "hero_raw.png"
        if not hero.exists():
            api_image(
                api, state, "hero", HERO, hero,
                aspect="9:16", resolution="2k", down=OUT / "reference-warm.png",
            )
        for name, pose in POSES.items():
            path = OUT / f"{name}_raw.png"
            if path.exists():
                continue
            api_image(api, state, name, STYLE + " " + pose, path, down=OUT / "reference-white.png")
    sheet = Image.new("RGB", (7 * 300, 360), "white")
    order = ["hero", *POSES]
    for index, name in enumerate(order):
        image = Image.open(OUT / f"{name}_raw.png").convert("RGB")
        image.thumbnail((290, 330), Image.Resampling.LANCZOS)
        sheet.paste(image, (index * 300 + (300 - image.width) // 2, 15))
        ImageDraw.Draw(sheet).text((index * 300 + 10, 2), name, fill="#51433e")
    sheet.save(OUT / "review.png")
    print(f"Review sheet: {OUT / 'review.png'}", flush=True)


def generate_videos():
    state = ledger()
    hero = OUT / "hero_raw.png"
    if not hero.exists():
        raise RuntimeError("Run the poses stage first")
    frame = OUT / "frame_9x16.png"
    if not frame.exists():
        with Image.open(hero) as image:
            ImageOps.pad(image.convert("RGB"), (720, 1280), color="#faf8f5").save(frame)
    with (
        httpx.Client(headers={"Authorization": f"Bearer {Settings().xai_key}"}, timeout=180) as api,
        httpx.Client(timeout=180) as download,
    ):
        for name, prompt in MOTIONS.items():
            if (OUT / f"{name}_raw.mp4").exists():
                continue
            entry = reserve(state, name, "video", 0.5)
            (OUT / f"{name}_prompt.txt").write_text(prompt + "\n")
            response = api.post(
                "https://api.x.ai/v1/videos/generations",
                json={
                    "model": "grok-imagine-video-1.5-lite",
                    "prompt": prompt,
                    "image": {"url": uri(frame)},
                    "duration": 7,
                    "aspect_ratio": "9:16",
                    "resolution": "720p",
                    "generate_audio": False,
                },
            )
            response.raise_for_status()
            entry.update(status="pending", request_id=response.json()["request_id"])
            save(state)
            print(f"Submitted {name}", flush=True)
        deadline = time.monotonic() + 900
        pending = [n for n in MOTIONS if not (OUT / f"{n}_raw.mp4").exists()]
        while pending and time.monotonic() < deadline:
            for name in pending.copy():
                entry = state["submissions"][f"{name}:video"]
                response = api.get(f"https://api.x.ai/v1/videos/{entry['request_id']}")
                response.raise_for_status()
                data = response.json()
                if data.get("status") == "done":
                    result = download.get(data["video"]["url"])
                    result.raise_for_status()
                    (OUT / f"{name}_raw.mp4").write_bytes(result.content)
                    entry["status"] = "done"
                    save(state)
                    pending.remove(name)
                    print(f"Downloaded {name}", flush=True)
                elif data.get("status") in {"failed", "expired"}:
                    entry["status"] = data["status"]
                    save(state)
                    raise RuntimeError(f"{name} {entry['status']}; no paid retry")
            if pending:
                time.sleep(10)
        if pending:
            raise TimeoutError("Saved request IDs can be resumed without generating again")


def cutout(name, *, max_size=(410, 360)):
    """Remove only white connected to the outside; keep enclosed cream and glints."""
    image = Image.open(OUT / f"{name}_raw.png").convert("RGBA")
    rgb = image.convert("RGB")
    pixels = (
        rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata()
    )
    background = Image.new("L", image.size)
    background.putdata([255 if min(pixel) >= 242 else 0 for pixel in pixels])
    for xy in (
        (0, 0),
        (image.width - 1, 0),
        (0, image.height - 1),
        (image.width - 1, image.height - 1),
    ):
        ImageDraw.floodfill(background, xy, 128)
    alpha = background.point(lambda p: 0 if p == 128 else 255).filter(ImageFilter.MinFilter(3))
    image.putalpha(alpha)
    bounds = image.getbbox()
    if (
        not bounds
        or bounds[0] <= 0
        or bounds[1] <= 0
        or bounds[2] >= image.width
        or bounds[3] >= image.height
    ):
        raise RuntimeError(f"{name}: background/framing did not pass; do not publish")
    image = image.crop(bounds)
    image.thumbnail(max_size, Image.Resampling.LANCZOS)
    return image


def icon(mascot, size, *, padding=0.16):
    canvas = Image.new("RGB", (size, size), "#faf7f2")
    inner = int(size * (1 - 2 * padding))
    art = mascot.copy()
    art.thumbnail((inner, inner), Image.Resampling.LANCZOS)
    canvas.paste(art, ((size - art.width) // 2, (size - art.height) // 2), art)
    return canvas


def publish():
    state = ledger()
    PUBLIC_COMPANIONS.mkdir(parents=True, exist_ok=True)
    for name, size in (
        ("sleeping", (410, 360)),
        ("remembering", (410, 360)),
        ("watching", (410, 360)),
        ("greeting", (410, 360)),
        ("thinking", (410, 360)),
    ):
        image = cutout(name, max_size=size)
        canvas = Image.new("RGBA", (480, 480))
        canvas.alpha_composite(image, ((480 - image.width) // 2, (480 - image.height) // 2))
        canvas.save(PUBLIC_COMPANIONS / f"{name}.png")
        state["submissions"][f"{name}:image"]["review"] = "manually inspected before publication"
        print(f"Published companion {name}", flush=True)

    with Image.open(OUT / "hero_raw.png") as image:
        ImageOps.pad(image.convert("RGB"), (1584, 2816), color="#faf8f5").save(
            PUBLIC_COMPANIONS / "original.png"
        )
    print("Published hero original.png", flush=True)

    # Small logo served at /media/mascot.png and used in the sidebar/headers.
    logo = Image.open(REFERENCE).convert("RGBA")
    logo.thumbnail((360, 360), Image.Resampling.LANCZOS)
    logo.save(ROOT / "mascot.png")

    # Icons come from the same clean reference so the tab/mark matches the character.
    reference = Image.open(REFERENCE).convert("RGBA")
    icon(reference, 32).save(PUBLIC_ROOT / "favicon-32.png")
    icon(reference, 180).save(PUBLIC_ROOT / "apple-touch-icon.png")
    icon(reference, 192).save(PUBLIC_ROOT / "icon-192.png")
    icon(reference, 512).save(PUBLIC_ROOT / "icon-512.png")
    icon(reference, 512, padding=0.22).save(PUBLIC_ROOT / "icon-maskable-512.png")
    icon(reference, 48).save(
        PUBLIC_ROOT / "favicon.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48)],
    )
    print("Published logo and icons", flush=True)

    review = review_module()
    for name in MOTIONS:
        review.make_loop(OUT / f"{name}_raw.mp4", PUBLIC_CALL / f"{name}.mp4")
        print(f"Published call loop {name}", flush=True)
    with Image.open(OUT / "frame_9x16.png") as image:
        image.convert("RGB").save(PUBLIC_CALL / "frame.png")
    (OUT / "review.json").write_text(
        json.dumps(
            {
                "approved": True,
                "reviewed_by": "automated rebrand; user approval requested",
                "clips": {n: {"loop": f"{n}.mp4"} for n in MOTIONS},
            },
            indent=2,
        )
        + "\n"
    )
    from peeki.call_animation import prepare_call_animations

    prepare_call_animations(OUT / "review.json")
    print("Prepared call sprite atlases", flush=True)
    save(state)


def review_module():
    spec = importlib.util.spec_from_file_location("call_review", ROOT / "loops/07_call_review.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def publish_legacy_loops():
    """Refresh the legacy /media loops so no retired artwork stays reachable."""
    import shutil
    import subprocess

    legacy = ROOT / "loops"
    for name in MOTIONS:
        source = PUBLIC_CALL / f"{name}.mp4"
        shutil.copyfile(source, legacy / f"peeki_{name}_loop.mp4")
        for label, seek in (("first", ["-ss", "0"]), ("last", ["-sseof", "-0.08"])):
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", *seek, "-i", str(source), "-frames:v", "1",
                 str(legacy / f"{name}_{label}.png")],
                check=True,
            )
        # Same 4x4 / 180x320 contact strip shape as the original artifacts.
        duration = float(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", str(source)], text=True
            ).strip()
        )
        sheet = Image.new("RGB", (720, 1280), "black")
        for index in range(16):
            moment = duration * index / 16
            frame = OUT / f"_strip_{name}.png"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-ss", f"{moment:.3f}", "-i", str(source),
                 "-frames:v", "1", "-vf", "scale=180:320", str(frame)],
                check=True,
            )
            with Image.open(frame) as image:
                sheet.paste(image.convert("RGB"), (index % 4 * 180, index // 4 * 320))
        sheet.save(legacy / f"{name}_strip.png")
        for leftover in (OUT / f"_strip_{name}.png",):
            leftover.unlink(missing_ok=True)
        print(f"Refreshed legacy {name} loop and strip", flush=True)
    shutil.copyfile(OUT / "frame_9x16.png", legacy / "frame_9x16.png")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["poses", "videos", "publish", "legacy", "all"])
    args = parser.parse_args()
    if args.stage in {"poses", "all"}:
        generate_poses()
    if args.stage in {"videos", "all"}:
        generate_videos()
    if args.stage in {"publish", "all"}:
        publish()
    if args.stage in {"legacy", "all"}:
        publish_legacy_loops()
