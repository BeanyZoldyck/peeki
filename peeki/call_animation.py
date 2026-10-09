"""Decode the two user-approved call loops once, at companion display size."""

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache

import av
from PIL import Image, ImageChops, ImageDraw, ImageOps

from peeki.config import ROOT

AVATAR_BOX = (108, 142, 244, 258)
AVATAR_SIZE = (AVATAR_BOX[2] - AVATAR_BOX[0], AVATAR_BOX[3] - AVATAR_BOX[1])


@dataclass(frozen=True)
class CallClip:
    frames: tuple
    fps: float

    def frame_at(self, seconds):
        return self.frames[int(max(0, seconds) * self.fps) % len(self.frames)]


def transparent_background(image):
    """Remove only connected outer background; preserve white belly and fur."""
    background = Image.new("RGB", image.size, image.getpixel((0, 0)))
    mask = (
        ImageChops.difference(image, background).convert("L").point(lambda p: 255 if p < 20 else 0)
    )
    for point in (
        (0, 0),
        (image.width - 1, 0),
        (0, image.height - 1),
        (image.width - 1, image.height - 1),
    ):
        if mask.getpixel(point) == 255:
            ImageDraw.floodfill(mask, point, 128)
    rgba = image.convert("RGBA")
    rgba.putalpha(mask.point(lambda p: 0 if p == 128 else 255))
    return rgba


def decode_call_animations():
    clips, bounds = {}, []
    for name in ("talking", "listening"):
        path = ROOT / "frontend/public/media/call-review" / f"{name}.mp4"
        with av.open(str(path)) as container:
            stream = container.streams.video[0]
            images = [
                frame.to_image().resize((180, 320), Image.Resampling.LANCZOS)
                for frame in container.decode(video=0)
            ]
            fps = float(stream.average_rate)
        if not images:
            raise ValueError(f"Empty approved {name} clip")
        clips[name] = (images, fps)
        for image in images:
            diff = ImageChops.difference(
                image, Image.new("RGB", image.size, image.getpixel((0, 0)))
            )
            bbox = diff.convert("L").point(lambda p: 255 if p > 35 else 0).getbbox()
            if bbox:
                bounds.append(bbox)
    if not bounds:
        raise ValueError("Approved clips contain no visible companion")
    # One crop/scale for BOTH clips and EVERY frame. Only empty portrait padding
    # is removed; never recenter or resize the mascot independently per frame.
    crop = (
        max(0, min(b[0] for b in bounds) - 3),
        max(0, min(b[1] for b in bounds) - 3),
        min(180, max(b[2] for b in bounds) + 3),
        min(320, max(b[3] for b in bounds) + 3),
    )
    result = {}
    for name, (images, fps) in clips.items():
        frames = []
        for image in images:
            resized = ImageOps.contain(image.crop(crop), AVATAR_SIZE, Image.Resampling.LANCZOS)
            rgba = transparent_background(resized)
            canvas = Image.new("RGBA", AVATAR_SIZE)
            canvas.alpha_composite(
                rgba, ((canvas.width - rgba.width) // 2, (canvas.height - rgba.height) // 2)
            )
            frames.append(canvas)
        result[name] = CallClip(tuple(frames), fps)
    return result


def prepare_call_animations(review_path=None):
    """Offline preparation, never in a live call's connection/startup path."""
    review_path = review_path or ROOT / "loops/call_review_20261004/review.json"
    review = json.loads(review_path.read_text())
    if review.get("approved") is not True:
        raise ValueError("User approval is required before preparing call companions")
    directory = ROOT / "frontend/public/media/call-review"
    manifest = {"approved": True, "frame_size": list(AVATAR_SIZE), "clips": {}}
    for name, clip in decode_call_animations().items():
        columns = 12
        sheet = Image.new(
            "RGBA",
            (
                columns * AVATAR_SIZE[0],
                ((len(clip.frames) + columns - 1) // columns) * AVATAR_SIZE[1],
            ),
        )
        for index, frame in enumerate(clip.frames):
            sheet.paste(
                frame, (index % columns * AVATAR_SIZE[0], index // columns * AVATAR_SIZE[1])
            )
        sheet.save(directory / f"{name}_atlas.png")
        manifest["clips"][name] = {
            "fps": clip.fps,
            "frames": len(clip.frames),
            "columns": columns,
            "source_sha256": hashlib.sha256((directory / f"{name}.mp4").read_bytes()).hexdigest(),
        }
    (directory / "atlas_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


@lru_cache(maxsize=1)
def load_call_animations():
    # Pre-baked tiny RGBA frames avoid video decoding, resizing and background
    # extraction during a call. Load once and share immutable images across calls.
    directory = ROOT / "frontend/public/media/call-review"
    manifest = json.loads((directory / "atlas_manifest.json").read_text())
    if manifest.get("approved") is not True or manifest["frame_size"] != list(AVATAR_SIZE):
        raise ValueError("Call companion assets are not approved/prepared for this layout")
    clips = {}
    for name in ("talking", "listening"):
        info = manifest["clips"][name]
        if (
            hashlib.sha256((directory / f"{name}.mp4").read_bytes()).hexdigest()
            != info["source_sha256"]
        ):
            raise ValueError("Approved clip changed; prepare/review assets before use")
        with Image.open(directory / f"{name}_atlas.png") as source:
            sheet = source.convert("RGBA")
        frames = []
        for index in range(info["frames"]):
            x, y = (
                index % info["columns"] * AVATAR_SIZE[0],
                index // info["columns"] * AVATAR_SIZE[1],
            )
            frames.append(sheet.crop((x, y, x + AVATAR_SIZE[0], y + AVATAR_SIZE[1])))
        clips[name] = CallClip(tuple(frames), info["fps"])
    return clips


if __name__ == "__main__":
    prepare_call_animations()
