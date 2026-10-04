import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest


def review_module():
    path = Path(__file__).resolve().parents[1] / "loops/07_call_review.py"
    spec = importlib.util.spec_from_file_location("call_review", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_call_batch_is_reserved_once_and_separate_from_old_assets(tmp_path, monkeypatch):
    module = review_module()
    assert module.OUT.name == "call_review_20261004"
    monkeypatch.setattr(module, "OUT", tmp_path)
    monkeypatch.setattr(module, "LEDGER", tmp_path / "generation.json")
    state = module.ledger()
    for name, amount in (("frame", 0.2), ("talking", 0.5), ("listening", 0.5)):
        module.reserve(state, name, amount)
    stored = json.loads(module.LEDGER.read_text())
    assert stored["reserved_usd"] == 1.2
    assert stored["approval"] == "pending user review"
    with pytest.raises(RuntimeError, match="paid retry"):
        module.reserve(state, "talking", 0.5)
    with pytest.raises(RuntimeError, match="cap exceeded"):
        module.reserve(state, "another", 0.5)
    assert json.loads(module.LEDGER.read_text()) == stored


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="Requires ffmpeg")
def test_crossfade_loop_is_portrait_silent_and_half_a_second_shorter(tmp_path):
    module = review_module()
    source, dest = tmp_path / "raw.mp4", tmp_path / "loop.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=180x320:rate=24:duration=7",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=7",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
    )
    module.make_loop(source, dest)
    data = module.probe(dest)
    assert not any(stream["codec_type"] == "audio" for stream in data["streams"])
    video = next(stream for stream in data["streams"] if stream["codec_type"] == "video")
    assert (video["width"], video["height"]) == (720, 1280)
    assert video["sample_aspect_ratio"] == "1:1"
    assert abs(float(data["format"]["duration"]) - 6.5) < 0.1
