import asyncio
import io
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from agent import PeekiAgent
from peeki.calls import (
    HEIGHT,
    SAFE_LEFT,
    SAFE_RIGHT,
    WIDTH,
    PeekiCall,
    render_video,
    speech_text,
    wrap_caption,
)
from peeki.config import Settings
from peeki.db import utcnow
from peeki.runtime import Runtime
from peeki.server import create_app
from peeki.vision import Frame, decode_jpeg


def test_video_preserves_camera_proportions_and_replaces_missing_feed():
    buffer = io.BytesIO()
    Image.new("RGB", (320, 240), "red").save(buffer, "JPEG")
    image = Image.frombytes("RGB", (WIDTH, HEIGHT), render_video(buffer.getvalue(), "A reply"))
    assert (WIDTH, HEIGHT) == (720, 1280)
    assert image.getpixel((360, 468))[0] > 240
    assert image.getpixel((360, 1200)) == (250, 248, 245)
    offline = Image.frombytes("RGB", (WIDTH, HEIGHT), render_video(None, "A reply"))
    assert offline.getpixel((360, 350)) != image.getpixel((360, 350))


def test_portrait_call_content_survives_tall_phone_aspect_fill():
    caption = "I'm happy you're here with me! We can check memories, set watches, or look through my camera together."
    portrait = Image.frombytes("RGB", (WIDTH, HEIGHT), render_video(None, caption))
    bounds = ImageChops.difference(portrait, Image.new("RGB", portrait.size, "#faf8f5")).getbbox()
    assert bounds[0] >= SAFE_LEFT
    assert bounds[2] <= SAFE_RIGHT + 1
    assert bounds[1] >= 160
    assert bounds[3] <= 1011
    # Match the user's 924x2000 screenshot: aspect-fill crops the sides.
    visible_width = HEIGHT * 924 / 2000
    crop_left = (WIDTH - visible_width) / 2
    assert bounds[0] > crop_left
    assert bounds[2] < WIDTH - crop_left
    phone = ImageOps.fit(portrait, (390, 844))
    phone_bounds = ImageChops.difference(phone, Image.new("RGB", phone.size, "#faf8f5")).getbbox()
    assert phone_bounds[0] > 10 and phone_bounds[2] < 380
    assert phone_bounds[1] > 100 and phone_bounds[3] < 675


def test_captions_wrap_by_pixel_width_even_for_wide_and_unbroken_text():
    draw = ImageDraw.Draw(Image.new("RGB", (WIDTH, HEIGHT)))
    font = ImageFont.truetype("DejaVuSans.ttf", 28)
    for text in ("WWW " * 80, "W" * 200, "A short caption."):
        lines = wrap_caption(draw, text, font, 488, 6)
        assert 0 < len(lines) <= 6
        assert all(draw.textlength(line, font=font) <= 488 for line in lines)
    assert wrap_caption(draw, "W" * 200, font, 488, 6)[-1].endswith("…")


def test_call_frame_requires_auth_and_never_returns_paused_or_stale_images():
    settings = Settings(database_url="", anthropic_key="", agent_token="call-test")
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/internal/camera/call.jpg").status_code == 401
        buffer = io.BytesIO()
        Image.new("RGB", (320, 240), "red").save(buffer, "JPEG")
        jpeg = buffer.getvalue()
        thumbnail, width, height = decode_jpeg(jpeg)
        now = utcnow()
        app.state.runtime.frame = Frame(jpeg, "test", now, now, thumbnail, width, height)
        headers = {"Authorization": "Bearer call-test"}
        assert client.get("/internal/camera/call.jpg", headers=headers).content == jpeg
        app.state.runtime.camera_enabled = False
        assert client.get("/internal/camera/call.jpg", headers=headers).status_code == 404
        app.state.runtime.camera_enabled = True
        app.state.runtime.frame.received_at = now - timedelta(seconds=4)
        assert client.get("/internal/camera/call.jpg", headers=headers).status_code == 404


async def test_portal_camera_tool_can_save_its_reply_after_epoch_change():
    runtime = Runtime(Settings(database_url="", anthropic_key=""))
    stored = []

    class Pool:
        async def fetchval(self, query, *args):
            return runtime.privacy_epoch + 1 if query.startswith("UPDATE devices") else None

        async def execute(self, *args):
            return None

    pool = Pool()

    async def history(*args):
        return []

    async def turn(chat_id, request_id, role, content):
        stored.append((role, content))

    runtime.db = SimpleNamespace(
        pool=pool, error="", ready=lambda: pool, history=history, turn=turn
    )
    count = 0

    async def complete(messages, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "resume",
                        "type": "function",
                        "function": {
                            "name": "set_camera",
                            "arguments": '{"enabled":true}',
                        },
                    }
                ],
            }, {}
        return {"role": "assistant", "content": "My camera is on."}, {}

    runtime.llm = SimpleNamespace(complete=complete)
    assert await runtime.chat("portal", "resume-turn", "Resume your camera") == "My camera is on."
    assert runtime.privacy_epoch == 1
    assert stored[-1] == ("assistant", "My camera is on.")


def fake_agent():
    agent = PeekiAgent.__new__(PeekiAgent)
    agent.settings = SimpleNamespace(elevenlabs_key="test-stt")
    agent.owner = {"chat_id": "owner"}
    agent.calls, agent.call_tasks, agent.call_revisions = {}, {}, {}
    agent.relay = SimpleNamespace(calls=SimpleNamespace(end=AsyncMock()))
    return agent


async def test_calls_are_owner_only_deduplicated_and_canceled_on_hangup(monkeypatch):
    agent = fake_agent()
    started = asyncio.Event()

    async def run(session):
        started.set()
        await session.done.wait()

    monkeypatch.setattr(PeekiCall, "run", run)
    event = {
        "event_type": "call.created",
        "data": {
            "call": {
                "id": "one",
                "chat_id": "stranger",
                "revision": 1,
                "status": "ringing",
            }
        },
    }
    await agent.handle_call_event(event)
    agent.relay.calls.end.assert_awaited_once_with("one")
    assert not agent.call_tasks
    event["data"]["call"].update(id="two", chat_id="owner")
    await agent.handle_call_event(event)
    await started.wait()
    task = agent.call_tasks["two"]
    await agent.handle_call_event(event)
    assert agent.call_tasks["two"] is task
    event["data"]["call"].update(revision=2, status="completed")
    await agent.handle_call_event(event)
    await asyncio.gather(task, return_exceptions=True)
    assert not agent.call_tasks
    assert not agent.calls


async def test_only_committed_speech_triggers_turns():
    session = PeekiCall(SimpleNamespace(), "test", "owner")
    keep_open = asyncio.Event()

    async def socket():
        yield json.dumps({"message_type": "partial_transcript", "text": "flash"})
        yield json.dumps({"message_type": "committed_transcript", "text": "flash your light"})
        await keep_open.wait()

    task = asyncio.create_task(session.read_transcripts(socket()))
    request_id, text = await session.turns.get()
    assert request_id.startswith("call-test-")
    assert text == "flash your light"
    assert session.turns.empty()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_call_turn_reuses_shared_brain_and_idempotent_send_after_failure():
    reply = "The camera is paused."
    send = AsyncMock(side_effect=[RuntimeError("uncertain send"), {}])
    agent = SimpleNamespace(
        answer=AsyncMock(return_value=reply),
        call_llm=object(),
        relay=SimpleNamespace(chats=SimpleNamespace(messages=SimpleNamespace(send=send))),
    )
    session = PeekiCall(agent, "test", "owner")
    session.turns.put_nowait(("stable-turn-id", "Is your camera paused?"))
    task = asyncio.create_task(session.answer_turns())
    async with asyncio.timeout(5):
        while send.await_count < 2:
            await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert session.caption == reply
    assert agent.answer.call_args.kwargs["llm"] is agent.call_llm
    assert agent.answer.call_args.args[1] == "stable-turn-id"
    assert send.call_args_list[0] == send.call_args_list[1]
    assert session.speech_queue.qsize() == 1


async def test_failed_turn_does_not_drop_the_call_or_block_next_turn():
    reported = asyncio.Event()
    delivered = asyncio.Event()

    async def send(*args):
        delivered.set()

    agent = SimpleNamespace(
        answer=AsyncMock(side_effect=[RuntimeError("save failed")] * 3 + ["I'm still here."]),
        call_llm=object(),
        relay=SimpleNamespace(chats=SimpleNamespace(messages=SimpleNamespace(send=send))),
    )
    session = PeekiCall(agent, "test", "owner")

    async def report(request_id):
        reported.set()

    session.report_turn_failure = report
    session.turns.put_nowait(("failed", "Resume your camera"))
    session.turns.put_nowait(("next", "Are you still there?"))
    task = asyncio.create_task(session.answer_turns())
    try:
        async with asyncio.timeout(6):
            await reported.wait()
            await delivered.wait()
        assert not task.done()
        assert not session.done.is_set()
        assert session.caption == "I'm still here."
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_audio_backpressure_ends_call_instead_of_altering_commands():
    session = PeekiCall(SimpleNamespace(), "test", "owner")
    frame = SimpleNamespace(
        sample_rate=16000, channel_count=1, samples=np.zeros(320, dtype=np.int16)
    )
    for _ in range(101):
        session.receive_audio(frame)
    assert session.done.is_set()
    assert isinstance(session.failure, RuntimeError)


def test_speech_omits_evidence_ids_and_formatting():
    assert (
        speech_text("**Saved it.** [memory:abc-123] See [notes](https://peeki.tech).")
        == "Saved it.  See notes."
    )


async def test_selected_voice_streams_pcm_to_relay():
    from peeki.calls import VOICE_SETTINGS

    pcm = np.array([1000, -1000] * 3000, dtype="<i2").tobytes()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, content=pcm)

    agent = SimpleNamespace(
        settings=Settings(elevenlabs_key="test-key", call_tts_model="eleven_multilingual_v2")
    )
    session = PeekiCall(agent, "test", "owner")
    transport = SimpleNamespace(
        queued_audio_ms=lambda: 0, write_audio=AsyncMock(), wait_for_playout=AsyncMock()
    )
    session.transport = transport
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        session.tts_client = client
        await session.speak("Hello! [memory:some-uuid]", session.speech_revision)
    request = requests[0]
    assert request.url.path == "/v1/text-to-speech/BRruTxiLM2nszrcCIpz1/stream"
    assert request.url.params["output_format"] == "pcm_24000"
    body = json.loads(request.content)
    assert body["model_id"] == "eleven_multilingual_v2"
    assert body["voice_settings"] == VOICE_SETTINGS
    assert "memory:" not in body["text"]
    frames = [call.args[0] for call in transport.write_audio.call_args_list]
    assert b"".join(frame.samples.tobytes() for frame in frames) == pcm
    assert all(frame.sample_rate == 24000 and frame.channel_count == 1 for frame in frames)
    transport.wait_for_playout.assert_awaited_once()


async def test_interruption_cancels_synthesis_clears_playout_and_obsolete_replies():
    session = PeekiCall(SimpleNamespace(), "test", "owner")
    cleared = []
    session.transport = SimpleNamespace(clear_audio=lambda: cleared.append(True))
    session.speech_queue.put_nowait(("old reply", 0))
    session.speech_task = asyncio.create_task(asyncio.Event().wait())
    session.interrupt_speech()
    await asyncio.gather(session.speech_task, return_exceptions=True)
    assert session.speech_task.cancelled()
    assert session.speech_revision == 1
    assert session.speech_queue.empty()
    assert cleared == [True]


async def test_call_startup_joins_before_muting_and_cleans_up(monkeypatch):
    import relaymessenger.calls

    import peeki.calls

    sequence = []

    class Transport:
        def __init__(self, **kwargs):
            self.connected = False

        def on(self, *args):
            pass

        async def publish_track(self, track):
            sequence.append("publish")

        async def connect(self):
            self.connected = True
            sequence.append("connect")

        def set_muted(self, muted):
            assert self.connected, "Mute cannot be sent before the room connects"
            assert muted is False
            sequence.append("unmute")

        def clear_audio(self):
            pass

        def close(self):
            sequence.append("close")

    class SocketContext:
        async def __aenter__(self):
            sequence.append("stt-open")
            return object()

        async def __aexit__(self, *args):
            sequence.append("stt-close")

    async def wait(session, *args):
        await asyncio.Event().wait()

    async def end(session, source):
        session.done.set()

    monkeypatch.setenv("RELAY_AGENT_TOKEN", "test-not-a-secret")
    monkeypatch.setattr(relaymessenger.calls, "RelayCallTransport", Transport)
    monkeypatch.setattr(peeki.calls.websockets, "connect", lambda *args, **kwargs: SocketContext())
    for name in ("send_audio", "read_transcripts", "answer_turns", "update_camera"):
        monkeypatch.setattr(PeekiCall, name, wait)
    monkeypatch.setattr(PeekiCall, "send_video", end)
    agent = SimpleNamespace(
        relay=SimpleNamespace(base_url="https://api.relayapp.im"),
        settings=Settings(elevenlabs_key="test-not-a-secret"),
    )
    session = PeekiCall(agent, "test-call", "owner")
    await session.run()
    assert sequence == ["publish", "stt-open", "connect", "unmute", "stt-close", "close"]
    assert session.done.is_set()
