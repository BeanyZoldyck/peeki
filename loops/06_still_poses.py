"""Five reference-based still edits, manually reviewed before publishing.

PYTHONPATH=. uv run python loops/06_still_poses.py generate
PYTHONPATH=. uv run python loops/06_still_poses.py publish sleeping remembering ...
No video API. Each image reserves $0.12 in the existing $3 ledger; no paid retry.
"""

import argparse
import base64
import importlib.util
import json
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFilter

from peeki.config import Settings

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "loops/companions/stills"
PUBLIC = ROOT / "frontend/public/media/companions"
POSES = {
    "sleeping": "Peeki lies naturally on its belly, body horizontal pointing right, with its "
    "head on the left, head tilted only 15 degrees (NOT rotated sideways 90 degrees). Eyes "
    "gently closed. One SHORT forepaw supports its cheek, the other SHORT forepaw drapes "
    "down over an implied ledge. Forepaw length at most one quarter of head height, same "
    "stubby anatomy as the reference. Exactly two arms and two rear feet, rear feet tucked "
    "to the right. No extra ears, paws or tails. The ledge itself must NOT be drawn.",
    "remembering": "Peeki sits upright, looking gently down at a small open dusty-rose book "
    "held with BOTH short forepaws in its lap. Its two small rear feet are visible beneath "
    "the book. A fond, quiet expression. Book has plain cream pages, no words. Original "
    "face proportions, not a new bear design. Red belly emblem visible above the book.",
    "watching": "Peeki stands firmly on BOTH short rear feet, one SHORT forepaw lifted to "
    "shade its eyes, looking attentively to the left. Other short forepaw by its side. "
    "Exactly two arms and two feet. Do not lift a leg, do not stretch the neck.",
    "greeting": "Peeki sits with its two little rear feet visible. One SHORT forepaw raised "
    "in a modest wave, the other on its lap. Tiny friendly closed-mouth smile. The same "
    "original head-to-body proportions, no oversized ears or inflated head.",
    "thinking": "Peeki sits with both rear feet visible, one SHORT forepaw resting gently "
    "against its cheek, other forepaw on its lap. Eyes looking slightly upward. A small "
    "curious closed-mouth expression. No floating hands, no third arm, no elongated limbs.",
}
STYLE = (
    "Create a single polished STILL illustration of the exact Peeki mascot in the reference "
    "image in a different pose. This is a pose edit, NOT a redesign. Preserve the original "
    "cream fur (#FEF0CA), pink ear interiors and paw pads, white belly, red circular belly "
    "button with four dark dots, dark brown hand-drawn outlines, original round face and "
    "original head/body proportions. Flat 2D art. No gradients, no glossy 3D, no texture, "
    "no clothing. TWO ears, TWO short arms, TWO short legs. Small closed mouth, no teeth, "
    "no tongue. No text, no letters, no props except those specifically requested. "
    "Full silhouette centered on a perfectly solid white #FFFFFF square background, "
    "15 percent clear margin on ALL sides, no cropping. No floor, no shadows, no scenery. "
)


def budget_module():
    spec = importlib.util.spec_from_file_location("budget", ROOT / "loops/04_page_companions.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def generate():
    OUT.mkdir(parents=True, exist_ok=True)
    original = Image.open(ROOT / "mascot.png").convert("RGBA")
    reference = Image.new("RGBA", original.size, "white")
    reference.alpha_composite(original)
    reference.convert("RGB").save(OUT / "original-reference.png")
    uri = (
        "data:image/png;base64,"
        + base64.b64encode((OUT / "original-reference.png").read_bytes()).decode()
    )
    budget = budget_module()
    ledger = json.loads(budget.LEDGER.read_text())
    with (
        httpx.Client(headers={"Authorization": f"Bearer {Settings().xai_key}"}, timeout=240) as api,
        httpx.Client(timeout=120) as download,
    ):
        for name, pose in POSES.items():
            path = OUT / f"{name}_raw.png"
            if path.exists():
                continue
            entry = budget.reserve(ledger, f"{name}-final-still", "image", 0.12)
            (OUT / f"{name}_prompt.txt").write_text(STYLE + pose)
            response = api.post(
                "https://api.x.ai/v1/images/edits",
                json={
                    "model": "grok-imagine-image-2.0",
                    "quality": "low",
                    "resolution": "1k",
                    "prompt": STYLE + pose,
                    "image": {"url": uri, "type": "image_url"},
                    "aspect_ratio": "1:1",
                    "n": 1,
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
            entry.update(status="done", model="grok-imagine-image-2.0", review="pending")
            budget.save(ledger)
            print(
                f"Saved {name} still for review; total reservation ${ledger['reserved_usd']:.2f}",
                flush=True,
            )
    sheet = Image.new("RGB", (6 * 300, 340), "white")
    for i, name in enumerate(("original-reference", *POSES)):
        path = OUT / (f"{name}.png" if i == 0 else f"{name}_raw.png")
        image = Image.open(path).convert("RGB")
        image.thumbnail((290, 300), Image.Resampling.LANCZOS)
        sheet.paste(image, (i * 300 + (300 - image.width) // 2, 30))
        ImageDraw.Draw(sheet).text((i * 300 + 10, 10), name, fill="#51433e")
    sheet.save(OUT / "review.png")


def publish(names):
    budget = budget_module()
    ledger = json.loads(budget.LEDGER.read_text())
    for name in names:
        image = Image.open(OUT / f"{name}_raw.png").convert("RGBA")
        # Remove only white connected to the outside. Enclosed white belly/book
        # pixels remain intact; no chroma despill or distortion of fur colors.
        rgb = image.convert("RGB")
        background = Image.new("L", image.size)
        background.putdata([255 if min(pixel) >= 242 else 0 for pixel in rgb.getdata()])
        for xy in (
            (0, 0),
            (image.width - 1, 0),
            (0, image.height - 1),
            (image.width - 1, image.height - 1),
        ):
            ImageDraw.floodfill(background, xy, 128)
        alpha = background.point(lambda p: 0 if p == 128 else 255)
        # Contract the white fringe at the outside of the silhouette only.
        alpha = alpha.filter(ImageFilter.MinFilter(3))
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
        image.thumbnail((410, 360), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (480, 480))
        canvas.alpha_composite(image, ((480 - image.width) // 2, (480 - image.height) // 2))
        canvas.save(PUBLIC / f"{name}.png")
        ledger["submissions"][f"{name}-final-still:image"]["review"] = (
            "manually inspected before publication"
        )
        budget.save(ledger)
        print(
            f"Published static {name} ({image.width} x {image.height}, no stretching)", flush=True
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["generate", "publish"])
    parser.add_argument("names", nargs="*", choices=list(POSES))
    args = parser.parse_args()
    generate() if args.stage == "generate" else publish(args.names)
