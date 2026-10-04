"""Generate Peeki's square favicon and mobile home-screen icons.

The source mascot is a transparent, portrait PNG, which renders poorly as a
browser or home-screen icon. This draws it centered on the portal's cream
background and writes the sizes mobile devices expect.

Run: uv run scripts/make_icons.py
"""

import pathlib

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "mascot.png"
OUT = ROOT / "frontend" / "public"
BACKGROUND = (250, 247, 242, 255)  # --cream #faf7f2


def icon(size: int, margin: float) -> Image.Image:
    bear = Image.open(SOURCE).convert("RGBA")
    canvas = Image.new("RGBA", (size, size), BACKGROUND)
    target = int(size * (1 - 2 * margin))
    scale = min(target / bear.width, target / bear.height)
    bear = bear.resize((round(bear.width * scale), round(bear.height * scale)), Image.LANCZOS)
    canvas.alpha_composite(bear, ((size - bear.width) // 2, (size - bear.height) // 2))
    return canvas


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # Rounded look for normal icons; extra padding so Android's mask never clips the bear.
    for name, size, margin in (
        ("favicon-32.png", 32, 0.10),
        ("icon-192.png", 192, 0.10),
        ("icon-512.png", 512, 0.10),
        ("icon-maskable-512.png", 512, 0.22),
        ("apple-touch-icon.png", 180, 0.12),
    ):
        image = icon(size, margin)
        image.convert("RGB").save(OUT / name, optimize=True)
    # Multi-resolution .ico for legacy tabs; transparent PNG covers modern tabs.
    icon(48, 0.10).convert("RGB").save(
        OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)]
    )
    print(f"Wrote icons to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
