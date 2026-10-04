"""New, review-only call clips. Never modifies the running call or public assets.

PYTHONPATH=. uv run python loops/07_call_review.py frame
# Inspect frame_9x16.png before proceeding.
PYTHONPATH=. uv run python loops/07_call_review.py videos
PYTHONPATH=. uv run python loops/07_call_review.py process

Paid submissions are reserved before I/O, never automatically retried. This
new user-requested batch has its own $1.20 conservative reservation ceiling;
the previous generation ledgers remain untouched. Review approval is manual.
"""

import argparse
import base64
import json
import subprocess
import time

import httpx
from PIL import Image, ImageDraw, ImageOps

from peeki.config import ROOT, Settings

OUT = ROOT / "loops/call_review_20261004"
LEDGER = OUT / "generation.json"
FRAME_PROMPT = (
    "Extend this exact profile picture into a vertical 9:16 portrait frame. "
    "Preserve the SAME original Peeki bear, identical round head/body proportions, "
    "cream fur, pink inner ears and paw pads, white belly, red circular belly button "
    "with four dark dots, thick dark brown outline and flat 2D cartoon style. "
    "Only change its mouth to a tiny simple CLOSED friendly mouth, no teeth, tongue "
    "or open jaw. Keep its two eyes open. Do not redesign or add limbs, ears, props "
    "or clothing. Full body, both short arms and both short legs visible. Same neutral "
    "standing pose. Center the bear, approximately 55 percent of frame height. Add "
    "plain solid warm off-white #FAF8F5 background above and below, no shadows, "
    "floor, texture, text or watermark. Preserve original art, not a new bear."
)
COMMON = (
    "Animate ONLY the exact original 2D Peeki bear in this reference frame. "
    "Completely locked camera: NO pan, zoom, shake, cuts or reframing. Same scale "
    "and position throughout, fixed body and feet. Preserve original anatomy, "
    "colors, outline thickness, ears, nose, red belly emblem and flat art style. "
    "Background remains perfectly still and flat warm off-white. No new objects, "
    "letters, accessories, extra limbs or changing character design. Gentle, small "
    "character motion only. Start and end in the same relaxed reference pose. "
)
PROMPTS = {
    "talking": COMMON + "Peeki is warmly speaking: its tiny cartoon mouth repeatedly "
    "opens and closes naturally as it talks, with modest mouth shapes, no visible "
    "teeth or tongue, no exaggerated jaw. Occasional natural blink, tiny friendly "
    "nods. ONLY mouth, eyelids and subtle head motion; body never inflates or grows.",
    "listening": COMMON + "Peeki is quietly listening, NOT speaking. Its little mouth "
    "stays completely CLOSED and motionless throughout. Two gentle natural blinks "
    "and a small slow attentive nod, with a tiny cute head tilt returning to neutral. "
    "No lip movement or mouth opening. Body never inflates or grows.",
}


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
            "cap_usd": 1.2,
            "reserved_usd": 0,
            "approval": "pending user review",
            "source": "mascot.png (original Peeki profile artwork)",
            "submissions": {},
            "note": "Reservation estimate, not an invoice. No automatic paid retries.",
        }
    )


def reserve(state, name, amount):
    if name in state["submissions"]:
        raise RuntimeError(f"{name} already submitted; no paid retry")
    if state["reserved_usd"] + amount > state["cap_usd"] + 1e-6:
        raise RuntimeError("Batch reservation cap exceeded")
    state["reserved_usd"] = round(state["reserved_usd"] + amount, 2)
    entry = state["submissions"][name] = {"status": "submitting", "reserved_usd": amount}
    save(state)
    return entry


def uri(path):
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def generate_frame():
    state = ledger()
    entry = reserve(state, "frame", 0.2)
    original = Image.open(ROOT / "mascot.png").convert("RGBA")
    reference = Image.new("RGBA", original.size, "#faf8f5")
    reference.alpha_composite(original)
    reference.convert("RGB").save(OUT / "profile_reference.png")
    (OUT / "frame_prompt.txt").write_text(FRAME_PROMPT)
    with httpx.Client(timeout=240) as client:
        response = client.post(
            "https://api.x.ai/v1/images/edits",
            headers={"Authorization": f"Bearer {Settings().xai_key}"},
            json={
                "model": "grok-imagine-image-2.0",
                "prompt": FRAME_PROMPT,
                "image": {"url": uri(OUT / "profile_reference.png"), "type": "image_url"},
                "aspect_ratio": "9:16",
                "resolution": "2k",
                "quality": "low",
                "response_format": "b64_json",
                "n": 1,
            },
        )
        response.raise_for_status()
        data = response.json()["data"][0]
        if data.get("b64_json"):
            raw = base64.b64decode(data["b64_json"])
        else:
            download = client.get(data["url"])
            download.raise_for_status()
            raw = download.content
    (OUT / "frame_generated.png").write_bytes(raw)
    # Normalize slight provider rounding without stretching the character.
    with Image.open(OUT / "frame_generated.png") as image:
        ImageOps.pad(image.convert("RGB"), (720, 1280), color="#faf8f5").save(
            OUT / "frame_9x16.png"
        )
    entry.update(status="done", model="grok-imagine-image-2.0")
    save(state)
    print("Extended profile frame saved for inspection", flush=True)


def generate_videos():
    state = ledger()
    frame = OUT / "frame_9x16.png"
    if not frame.exists():
        raise RuntimeError("Generate and inspect the portrait frame first")
    with (
        httpx.Client(headers={"Authorization": f"Bearer {Settings().xai_key}"}, timeout=180) as api,
        httpx.Client(timeout=180) as download,
    ):
        for name, prompt in PROMPTS.items():
            if name in state["submissions"]:
                if not state["submissions"][name].get("request_id"):
                    raise RuntimeError(f"Ambiguous or failed {name} submission; do not retry")
                continue
            entry = reserve(state, name, 0.5)
            (OUT / f"{name}_prompt.txt").write_text(prompt)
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
            entry.update(
                status="pending",
                request_id=response.json()["request_id"],
                model="grok-imagine-video-1.5-lite",
            )
            save(state)
            print(f"Submitted {name} (7s, 9:16)", flush=True)
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            pending = [name for name in PROMPTS if not (OUT / f"{name}_raw.mp4").exists()]
            if not pending:
                return
            for name in pending:
                entry = state["submissions"][name]
                response = api.get(f"https://api.x.ai/v1/videos/{entry['request_id']}")
                response.raise_for_status()
                data = response.json()
                if data.get("status") == "done":
                    if data["video"].get("respect_moderation") is False:
                        raise RuntimeError("Video withheld by moderation")
                    result = download.get(data["video"]["url"])
                    result.raise_for_status()
                    (OUT / f"{name}_raw.mp4").write_bytes(result.content)
                    entry["status"] = "done"
                    save(state)
                    print(f"Downloaded {name}; not published", flush=True)
                elif data.get("status") in ("expired", "failed"):
                    entry["status"] = data["status"]
                    save(state)
                    raise RuntimeError(f"{name} {entry['status']}; no paid retry")
            time.sleep(8)
    raise TimeoutError("Saved jobs can be polled again without another paid submission")


def probe(path):
    return json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            text=True,
        )
    )


def make_loop(src, dest):
    data = probe(src)
    duration = float(data["format"]["duration"])
    # Last 0.5s dissolves into first 0.5s. Output is naturally 0.5s shorter:
    # blend tail+head, then original middle; no reverse/ping-pong or freeze.
    end = duration - 0.5
    filters = (
        "[0:v]fps=24,scale=720:1280:force_original_aspect_ratio=decrease,"
        "pad=720:1280:(ow-iw)/2:(oh-ih)/2:color=0xfaf8f5,setsar=1,split=3[a][b][m];"
        "[a]trim=start=0:end=0.5,setpts=PTS-STARTPTS[head];"
        f"[b]trim=start={end}:end={duration},setpts=PTS-STARTPTS[tail];"
        f"[m]trim=start=0.5:end={end},setpts=PTS-STARTPTS[mid];"
        "[tail][head]xfade=transition=fade:duration=0.5:offset=0[blend];"
        "[blend][mid]concat=n=2:v=1:a=0,format=yuv420p[out]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(src),
            "-filter_complex",
            filters,
            "-map",
            "[out]",
            "-an",
            "-c:v",
            "libx264",
            "-crf",
            "18",
            "-preset",
            "medium",
            "-movflags",
            "+faststart",
            str(dest),
        ],
        check=True,
    )


def process():
    report = {"approved": False, "clips": {}}
    for name in PROMPTS:
        dest = OUT / f"{name}_loop.mp4"
        make_loop(OUT / f"{name}_raw.mp4", dest)
        data = probe(dest)
        video = next(s for s in data["streams"] if s["codec_type"] == "video")
        assert video["width"] == 720 and video["height"] == 1280
        assert not any(s["codec_type"] == "audio" for s in data["streams"])
        report["clips"][name] = {
            "duration": float(data["format"]["duration"]),
            "size": [720, 1280],
            "audio_tracks": 0,
        }
        # All-frame contact sheets, not just first/last thumbnails.
        frames = OUT / f"{name}_frames"
        frames.mkdir(exist_ok=True)
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(dest),
                "-vf",
                "scale=90:160",
                str(frames / "%04d.png"),
            ],
            check=True,
        )
        paths = sorted(frames.glob("*.png"))
        sheet = Image.new("RGB", (12 * 90, ((len(paths) + 11) // 12) * 180), "#faf8f5")
        for index, path in enumerate(paths):
            with Image.open(path) as image:
                x, y = index % 12 * 90, index // 12 * 180
                sheet.paste(image, (x, y + 20))
                ImageDraw.Draw(sheet).text((x + 2, y + 2), str(index), fill="#392f29")
        sheet.save(OUT / f"{name}_all_frames.png")
        print(f"{name}: {report['clips'][name]}, awaiting user review", flush=True)
    (OUT / "review.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["frame", "videos", "process"])
    args = parser.parse_args()
    {"frame": generate_frame, "videos": generate_videos, "process": process}[args.stage]()
