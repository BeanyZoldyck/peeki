#!/usr/bin/env python3
"""Step 3: turn each 7s clip into a seamless loop.

Takes the last 0.5s (the tail) and cross-dissolves it into the first 0.5s
(the head) over 0.5s, then plays the untouched middle. Because the blended
head now flows out of the tail, the end of the clip joins its start with no
visible jump. Audio is stripped and the H.264 stream is re-encoded for clean
looping. Result length ~= 7.04 - 0.5 = 6.54s.
"""
import pathlib
import subprocess

OUT = pathlib.Path(__file__).resolve().parent
X = 0.5  # crossfade length in seconds


def dur(path: pathlib.Path) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        text=True,
    )
    return float(out.strip())


def make_loop(src: pathlib.Path, dest: pathlib.Path) -> None:
    d = dur(src)
    end_mid = round(d - X, 4)
    fc = (
        f"[0:v]split=3[a][b][m];"
        f"[a]trim=start=0:end={X},setpts=PTS-STARTPTS[head];"
        f"[b]trim=start={end_mid}:end={d},setpts=PTS-STARTPTS[tail];"
        f"[m]trim=start={X}:end={end_mid},setpts=PTS-STARTPTS[mid];"
        f"[tail][head]xfade=transition=fade:duration={X}:offset=0[xf];"
        f"[xf][mid]concat=n=2:v=1:a=0[outv]"
    )
    cmd = [
        "ffmpeg", "-y", "-i", str(src),
        "-filter_complex", fc, "-map", "[outv]",
        "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest),
    ]
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, capture_output=True)


def main() -> None:
    for name in ("talking", "listening"):
        make_loop(OUT / f"{name}_raw.mp4", OUT / f"peeki_{name}_loop.mp4")
    for name in ("talking", "listening"):
        p = OUT / f"peeki_{name}_loop.mp4"
        print(name, "->", dur(p), "s", flush=True)


if __name__ == "__main__":
    main()
