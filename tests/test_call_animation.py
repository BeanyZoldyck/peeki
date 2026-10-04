import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image

from peeki.call_animation import AVATAR_BOX, AVATAR_SIZE, CallClip, load_call_animations
from peeki.calls import (
    CAMERA_TOP,
    CAPTION_TOP,
    HEIGHT,
    SAFE_LEFT,
    SAFE_RIGHT,
    WIDTH,
    PeekiCall,
    render_video,
)


def test_approved_loops_decode_and_repeat_at_the_same_display_size():
    clips = load_call_animations()
    assert set(clips) == {"talking", "listening"}
    assert clips is load_call_animations()
    for clip in clips.values():
        assert len(clip.frames) > 100
        assert clip.fps == 24
        assert all(frame.size == AVATAR_SIZE and frame.mode == "RGBA" for frame in clip.frames)
        assert clip.frame_at(0) is clip.frame_at(len(clip.frames) / clip.fps)
        assert clip.frames[0].getchannel("A").getextrema() == (0, 255)


def test_companion_is_phone_safe_and_never_overlaps_camera_or_captions():
    assert AVATAR_BOX[0] >= SAFE_LEFT and AVATAR_BOX[2] <= SAFE_RIGHT
    assert AVATAR_BOX[3] < CAMERA_TOP < CAPTION_TOP
    buffer = io.BytesIO()
    Image.new("RGB", (640, 480), "red").save(buffer, "JPEG")
    plain = Image.frombytes("RGB", (WIDTH, HEIGHT), render_video(buffer.getvalue(), "Hello!"))
    frame = load_call_animations()["listening"].frame_at(0)
    animated = Image.frombytes(
        "RGB", (WIDTH, HEIGHT), render_video(buffer.getvalue(), "Hello!", companion=frame)
    )
    assert (
        plain.crop((0, CAMERA_TOP, WIDTH, HEIGHT)).tobytes()
        == animated.crop((0, CAMERA_TOP, WIDTH, HEIGHT)).tobytes()
    )


async def test_video_switches_to_talking_and_back_on_interruption(monkeypatch):
    import peeki.calls

    # Distinct fixed-color clips let this test see which state was composed.
    listening = Image.new("RGBA", AVATAR_SIZE, "blue")
    talking = Image.new("RGBA", AVATAR_SIZE, "green")
    monkeypatch.setattr(
        peeki.calls,
        "load_call_animations",
        lambda: {
            "listening": CallClip((listening,), 24),
            "talking": CallClip((talking,), 24),
        },
    )
    call = PeekiCall(SimpleNamespace(), "test", "owner")
    call.transport = SimpleNamespace(clear_audio=lambda: None)
    seen, finished = [], asyncio.Event()

    def capture(frame):
        image = Image.frombytes("RGB", (frame.width, frame.height), frame.data)
        seen.append(image.getpixel((AVATAR_BOX[0] + 5, AVATAR_BOX[1] + 5)))
        if len(seen) == 1:
            call.speaking = True
        elif len(seen) == 2:
            call.interrupt_speech()
        else:
            finished.set()

    task = asyncio.create_task(call.send_video(SimpleNamespace(capture_frame=capture)))
    try:
        await asyncio.wait_for(finished.wait(), 3)
        assert seen[:3] == [(0, 0, 255), (0, 128, 0), (0, 0, 255)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_talking_state_resets_on_playout_completion_and_synthesis_error():
    call = PeekiCall(SimpleNamespace(), "test", "owner")

    async def audio(*args):
        call.speaking = True

    call._speak_audio = audio
    await call.speak("Hello", 0)
    assert call.speaking is False
    call._speak_audio = AsyncMock(side_effect=RuntimeError("provider unavailable"))
    call.speaking = True
    try:
        await call.speak("Hello", 0)
    except RuntimeError:
        pass
    assert call.speaking is False
