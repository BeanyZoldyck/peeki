"""Relay calls: ElevenLabs STT/TTS, shared Claude tools, live camera + captions.

User-approved talking/listening loops accompany the live camera. No recorded audio/video. Only final
speech transcripts enter the same text conversation as Relay messages.
"""

import asyncio
import base64
import contextlib
import io
import json
import logging
import re
import time
from functools import lru_cache
from uuid import uuid4

import httpx
import websockets
from PIL import Image, ImageDraw, ImageFont, ImageOps

from peeki.call_animation import AVATAR_BOX, load_call_animations
from peeki.call_audio import install_opus_guard

log = logging.getLogger("peeki.calls")
# Relay aspect-fills video on phones. A 9:16 track plus horizontal safe
# margins survives the additional crop on taller (roughly 9:19.5) screens.
WIDTH, HEIGHT = 720, 1280
SAFE_LEFT, SAFE_RIGHT = 96, 624
CAMERA_TOP, CAMERA_BOTTOM = 270, 666
CAPTION_TOP, CAPTION_BOTTOM = 714, 1010
VOICE_SETTINGS = {
    "stability": 0.4,
    "similarity_boost": 0.75,
    "style": 0.5,
    "use_speaker_boost": True,
    "speed": 1.0,
}
TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech"
SILENCE = bytes(16000 // 4 * 2)  # 250 ms of 16 kHz PCM16


def voice_settings(model):
    # Eleven v4 only takes Stability and Similarity; Style, Speed and boost are v2 controls.
    if model.startswith("eleven_v4"):
        return {key: VOICE_SETTINGS[key] for key in ("stability", "similarity_boost")}
    return VOICE_SETTINGS


def stt_url(silence_seconds=0.8):
    return (
        "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
        # Auto-detect turned mumbles into Chinese and got replies in Korean.
        "?model_id=scribe_v2_realtime&audio_format=pcm_16000&language_code=en"
        f"&commit_strategy=vad&vad_silence_threshold_secs={silence_seconds:g}"
        "&include_timestamps=false"
    )


async def synthesize(client, settings, text, output_format="mp3_44100_128"):
    """A whole clip in Peeki's call voice, for Relay voice memos."""
    response = await client.post(
        f"{TTS_URL}/{settings.call_voice_id}",
        params={"output_format": output_format},
        headers={"xi-api-key": settings.elevenlabs_key},
        json={
            "text": speech_text(text),
            "model_id": settings.call_tts_model,
            "voice_settings": voice_settings(settings.call_tts_model),
        },
    )
    response.raise_for_status()
    return response.content


def speech_text(text):
    """Don't read evidence UUIDs and Markdown formatting aloud."""
    text = re.sub(r"\[memory:[^\]]+\]", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f\u200d]", "", text)
    return re.sub(r"[*`#]", "", text).strip()


SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


class SentenceStream:
    """Turn streamed reply text into whole sentences, so speech starts early."""

    def __init__(self, emit):
        self.emit, self.text, self.pending, self.emitted = emit, "", "", False

    def feed(self, delta):
        self.text += delta
        *sentences, self.pending = SENTENCE_END.split(self.pending + delta)
        for sentence in sentences:
            if sentence.strip():
                self.emitted = True
                self.emit(sentence)

    def flush(self):
        if self.pending.strip():
            self.emitted = True
            self.emit(self.pending)
        self.pending = ""


def wrap_caption(draw, text, font, width, max_lines):
    """Pixel-based wrapping, including long unbroken tokens and truncation."""
    lines, line = [], ""
    for word in text.split():
        candidate = f"{line} {word}" if line else word
        if draw.textlength(candidate, font=font) <= width:
            line = candidate
            continue
        if line:
            lines.append(line)
            line = ""
        for char in word:
            if line and draw.textlength(line + char, font=font) > width:
                lines.append(line)
                line = ""
            line += char
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        tail = lines[-1]
        while tail and draw.textlength(tail + "…", font=font) > width:
            tail = tail[:-1]
        lines[-1] = tail.rstrip() + "…"
    return lines


@lru_cache(maxsize=8)
def call_font(size):
    """Use a scalable Pillow fallback when the Linux system font is absent."""
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def render_video(jpeg, caption, heard="", companion=None):
    """Portrait safe-area composition, not a landscape frame stretched tall."""
    canvas = Image.new("RGB", (WIDTH, HEIGHT), "#faf8f5")
    draw = ImageDraw.Draw(canvas)
    font = call_font(28)
    small = call_font(20)
    title = call_font(40)
    heading_x = 420 if companion is not None else WIDTH // 2
    if companion is not None:
        canvas.paste(companion, AVATAR_BOX[:2], companion)
    draw.text((heading_x, 180), "peeki", anchor="mt", font=title, fill="#392f29")
    draw.text((heading_x, 238), "A little eye on things", anchor="mt", font=small, fill="#96704f")
    draw.rectangle((SAFE_LEFT, CAMERA_TOP, SAFE_RIGHT, CAMERA_BOTTOM), fill="#211e1b")
    if jpeg:
        with Image.open(io.BytesIO(jpeg)) as image:
            image = ImageOps.contain(
                image.convert("RGB"), (SAFE_RIGHT - SAFE_LEFT, CAMERA_BOTTOM - CAMERA_TOP)
            )
            canvas.paste(
                image,
                (
                    (WIDTH - image.width) // 2,
                    CAMERA_TOP + (CAMERA_BOTTOM - CAMERA_TOP - image.height) // 2,
                ),
            )
    else:
        for index, line in enumerate(
            ("My little eyes are resting.", "No live camera feed right now.")
        ):
            draw.text((WIDTH // 2, 433 + index * 38), line, anchor="mt", font=font, fill="#fef0ca")
    # Keep essential text away from top status bars and bottom call controls.
    draw.rounded_rectangle(
        (SAFE_LEFT, CAPTION_TOP, SAFE_RIGHT, CAPTION_BOTTOM), radius=18, fill="#f0e9df"
    )
    label = "PEEKI" if caption else "HEARD YOU" if heard else "PEEKI"
    draw.text((SAFE_LEFT + 20, CAPTION_TOP + 18), label, font=small, fill="#96704f")
    text = speech_text(caption or heard)
    for index, line in enumerate(wrap_caption(draw, text, font, SAFE_RIGHT - SAFE_LEFT - 40, 6)):
        draw.text((SAFE_LEFT + 20, CAPTION_TOP + 54 + index * 38), line, font=font, fill="#392f29")
    return canvas.tobytes()


class PeekiCall:
    def __init__(self, agent, call_id, chat_id, outbound=False):
        self.agent, self.call_id, self.chat_id = agent, call_id, chat_id
        # Peeki rang the owner: it joins while ringing and speaks once they pick up.
        self.outbound = outbound
        self.answered = asyncio.Event()
        self.turn_context = {}
        self.done = asyncio.Event()
        self.audio = asyncio.Queue(maxsize=100)
        self.turns = asyncio.Queue(maxsize=8)
        self.caption = ""
        self.heard = ""
        self.failure = None
        self.transport = None
        self.tts_client = None
        # One item per sentence while streaming.
        self.speech_queue = asyncio.Queue(maxsize=64)
        self.speech_task = None
        self.speech_revision = 0
        self.in_utterance = False
        self.voice_failed = False
        self.speaking = False
        self.latest_jpeg = None

    def interrupt_speech(self):
        self.speaking = False
        self.speech_revision += 1
        if self.speech_task:
            self.speech_task.cancel()
        if self.transport:
            self.transport.clear_audio()
        while not self.speech_queue.empty():
            self.speech_queue.get_nowait()

    def receive_audio(self, frame):
        if self.done.is_set():
            return
        if frame.sample_rate != 16000 or frame.channel_count != 1:
            self.failure = RuntimeError("Unexpected call audio format")
            self.done.set()
            return
        try:
            # Explicit little-endian PCM16, not a native-endian assumption.
            self.audio.put_nowait(frame.samples.astype("<i2", copy=False).tobytes())
        except asyncio.QueueFull:
            # Dropping audio could change a physical-action instruction.
            self.failure = RuntimeError("Call audio queue overflow")
            self.done.set()

    async def send_audio(self, socket):
        while True:
            try:
                chunk = await asyncio.wait_for(self.audio.get(), timeout=1)
            except TimeoutError:
                # Scribe closes a session after ~15 s without audio, e.g. while an
                # outbound call is still ringing. A quarter second of silence keeps it open.
                chunk = SILENCE
            await socket.send(
                json.dumps(
                    {
                        "message_type": "input_audio_chunk",
                        "audio_base_64": base64.b64encode(chunk).decode(),
                        "sample_rate": 16000,
                        "commit": False,
                    }
                )
            )

    async def read_transcripts(self, socket):
        async for raw in socket:
            event = json.loads(raw)
            kind = event.get("message_type", "")
            if (
                kind in ("partial_transcript", "committed_transcript")
                and event.get("text", "").strip()
            ):
                if not self.in_utterance:
                    self.interrupt_speech()
                    self.in_utterance = True
            if kind == "committed_transcript":
                text = event.get("text", "").strip()
                if text:
                    self.heard = text
                    self.caption = ""
                    self.turns.put_nowait((f"call-{self.call_id}-{uuid4()}", text))
                self.in_utterance = False
            elif kind in ("session_started", "partial_transcript", "warning"):
                continue
            elif event.get("error"):
                # Do not log provider bodies (which can contain user data).
                raise RuntimeError(f"Speech recognition failed: {kind}")
        raise RuntimeError("Speech recognition disconnected")

    async def answer_turns(self):
        while True:
            request_id, text = await self.turns.get()
            extra = self.turn_context.pop(request_id, {})
            revision = self.speech_revision
            speech_enqueued = False
            # Retries reuse the stored reply and tool request IDs. Never reflash
            # or recreate a watch just because a Relay send was uncertain.
            for attempt in range(3):
                stream = None
                if not speech_enqueued and revision == self.speech_revision:

                    def speak_sentence(sentence, revision=revision):
                        nonlocal speech_enqueued
                        if revision == self.speech_revision and not self.done.is_set():
                            speech_enqueued = True
                            with contextlib.suppress(asyncio.QueueFull):
                                self.speech_queue.put_nowait((sentence, revision))

                    stream = SentenceStream(speak_sentence)

                def on_delta(delta, stream=stream):
                    if stream:
                        stream.feed(delta)
                        self.caption = stream.text

                try:
                    reply = await self.agent.answer(
                        self.chat_id,
                        request_id,
                        text,
                        context={
                            "channel": "voice_relay_call",
                            "call_id": self.call_id,
                            "instructions": "You are on a voice call. Reply naturally in one or two short sentences, with no Markdown lists. Your words will be spoken in the selected Goofy Cartoon Kid voice, captioned on the ESP32 video, and sent to Relay chat. Use the same tools as text chat; never invent observations or claim actions succeeded before tool results.",
                            **extra,
                        },
                        llm=self.agent.call_llm,
                        on_delta=on_delta,
                    )
                    if self.done.is_set():
                        return
                    self.caption = reply
                    if stream and stream.emitted:
                        stream.flush()
                    elif not speech_enqueued and revision == self.speech_revision:
                        # A cached reply arrives whole, without streaming.
                        self.speech_queue.put_nowait((reply, revision))
                        speech_enqueued = True
                    await self.agent.relay.chats.messages.send(
                        self.chat_id,
                        {
                            "message": {
                                "parts": [{"type": "text", "value": reply}],
                                "idempotency_key": f"reply-{request_id}",
                            },
                        },
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if attempt == 2:
                        log.warning(
                            "Call turn failed (%s); keeping the call open", type(exc).__name__
                        )
                        await self.report_turn_failure(request_id)
                        break
                    await asyncio.sleep(1 + attempt)

    async def report_turn_failure(self, request_id):
        # Fresh context only: don't repeat facts that a concurrent privacy
        # change may have erased, and don't pretend an executed tool was undone.
        try:
            message, _ = await self.agent.call_llm.complete(
                [
                    {
                        "role": "system",
                        "content": "You are Peeki, a warm camera companion on a voice call. A request failed while finishing its reply. In one short sentence explain that you couldn't finish the reply and ask the owner to retry. Some actions may have completed: do not assert that nothing happened. Do not claim any specific camera state or observation.",
                    },
                    {
                        "role": "user",
                        "content": "Explain this failed turn briefly. The call remains connected.",
                    },
                ]
            )
            reply = message.get("content")
            if not reply or self.done.is_set():
                return
            self.caption = reply
            self.speech_queue.put_nowait((reply, self.speech_revision))
            await self.agent.relay.chats.messages.send(
                self.chat_id,
                {
                    "message": {
                        "parts": [{"type": "text", "value": reply}],
                        "idempotency_key": f"error-{request_id}",
                    },
                },
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Call error reply unavailable (%s); still listening", type(exc).__name__)

    async def speak(self, text, revision):
        try:
            await self._speak_audio(text, revision)
        finally:
            # Stay "talking" between streamed sentences; an interruption empties the queue.
            self.speaking = not self.speech_queue.empty()

    async def _speak_audio(self, text, revision):
        import numpy as np
        from relaymessenger.calls import RelayAudioFrame

        text = speech_text(text)
        if not text:
            return
        settings = self.agent.settings
        samples_sent = 0
        log.info("Call speech synthesis started: %s", self.call_id)
        async with self.tts_client.stream(
            "POST",
            f"{TTS_URL}/{settings.call_voice_id}/stream",
            params={"output_format": "pcm_24000"},
            headers={"xi-api-key": settings.elevenlabs_key},
            json={
                "text": text,
                "model_id": settings.call_tts_model,
                "voice_settings": voice_settings(settings.call_tts_model),
            },
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(chunk_size=4800):
                if self.done.is_set() or revision != self.speech_revision:
                    return
                if len(chunk) % 2:
                    raise RuntimeError("Invalid PCM16 speech response")
                # Bound queued playout to about a second, keeping interruption
                # prompt and avoiding buffering the entire generated sentence.
                while self.transport.queued_audio_ms() > 1000:
                    await asyncio.sleep(0.05)
                await self.transport.write_audio(
                    RelayAudioFrame(np.frombuffer(chunk, dtype="<i2").copy(), 24000, 1)
                )
                self.speaking = True
                samples_sent += len(chunk) // 2
        # With another sentence queued, synthesize it while this one still plays.
        if self.speech_queue.empty():
            await self.transport.wait_for_playout()
        log.info("Call speech playout finished: %s (%d PCM samples)", self.call_id, samples_sent)

    async def speak_replies(self):
        while True:
            text, revision = await self.speech_queue.get()
            if self.voice_failed or revision != self.speech_revision:
                continue
            self.speech_task = asyncio.create_task(self.speak(text, revision))
            try:
                await self.speech_task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                # The caller interrupted the child TTS task; keep listening.
            except Exception as exc:
                self.voice_failed = True
                self.transport.clear_audio()
                status = (
                    exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                )
                log.warning(
                    "Call voice unavailable (%s, HTTP %s); captions remain active",
                    type(exc).__name__,
                    status,
                )
            finally:
                self.speech_task = None

    async def update_camera(self):
        # HTTP camera polling is independent of the animation's 24 FPS clock.
        while True:
            jpeg = None
            try:
                response = await self.agent.server.get("/internal/camera/call.jpg", timeout=2)
                if response.status_code == 200:
                    jpeg = response.content
                elif response.status_code != 404:
                    response.raise_for_status()
            except httpx.RequestError:
                pass
            self.latest_jpeg = jpeg
            await asyncio.sleep(0.25)

    async def send_video(self, source):
        from relaymessenger.calls import RelayVideoFrame

        try:
            clips = await asyncio.to_thread(load_call_animations)
        except Exception as exc:
            log.warning(
                "Call companion unavailable (%s); preserving camera and captions",
                type(exc).__name__,
            )
            clips = None
        state, started = "listening", time.monotonic()
        next_frame = started
        while True:
            now = time.monotonic()
            current = "talking" if self.speaking else "listening"
            if current != state:
                state, started = current, now
            companion = clips[state].frame_at(now - started) if clips else None
            # Rendering also replaces the previous live image immediately when
            # the server says paused/stale; no frozen image labelled as live.
            source.capture_frame(
                RelayVideoFrame(
                    WIDTH,
                    HEIGHT,
                    "rgb24",
                    render_video(self.latest_jpeg, self.caption, self.heard, companion),
                )
            )
            next_frame = max(next_frame + 1 / 24, time.monotonic())
            await asyncio.sleep(max(0, next_frame - time.monotonic()))

    async def greet_when_answered(self):
        try:
            await asyncio.wait_for(self.answered.wait(), timeout=45)
        except TimeoutError:
            log.info("Outbound call unanswered: %s", self.call_id)
            return  # Ending this worker hangs up.
        request_id = f"call-{self.call_id}-greeting"
        reason = self.agent.outbound.pop(self.call_id, {})
        self.turn_context[request_id] = {"why_peeki_called": reason}
        self.turns.put_nowait(
            (
                request_id,
                "You just rang the owner and they picked up this Relay call. In one or two short "
                "sentences, tell them why you called using why_peeki_called in task context. They can "
                "see your live camera. Do not run tools or invent anything beyond that context.",
            )
        )
        await self.done.wait()

    def announce(self, request_id, alert):
        """A watch fired mid-call: say it out loud instead of only texting."""
        self.turn_context[request_id] = {"watch_alert": alert}
        with contextlib.suppress(asyncio.QueueFull):
            self.turns.put_nowait(
                (
                    request_id,
                    "One of my watches just matched while we're on this call. Tell me about it in one "
                    "short sentence using watch_alert in task context; do not inspect the camera again.",
                )
            )

    async def run(self):
        import os

        from relaymessenger.calls import (
            LocalVideoTrack,
            RelayCallTransport,
            RelayInboundAudioFormat,
            VideoSource,
        )

        install_opus_guard()
        transport = RelayCallTransport(
            api_key=os.environ["RELAY_AGENT_TOKEN"],
            call_id=self.call_id,
            base_url=self.agent.relay.base_url,
            inbound_audio=RelayInboundAudioFormat(sample_rate=16000, channel_count=1),
        )
        transport.on("audio", self.receive_audio)
        transport.on("ended", lambda *_: self.done.set())
        source = VideoSource(WIDTH, HEIGHT)
        self.transport = transport
        tasks = []
        try:
            await transport.publish_track(
                LocalVideoTrack.create_video_track("peeki-camera", source)
            )
            # The join deadline is shorter than Relay's 32-second ring timeout.
            async with (
                websockets.connect(
                    stt_url(self.agent.settings.call_vad_seconds),
                    additional_headers={"xi-api-key": self.agent.settings.elevenlabs_key},
                    open_timeout=10,
                ) as socket,
                httpx.AsyncClient(timeout=httpx.Timeout(45, connect=10)) as tts_client,
            ):
                self.tts_client = tts_client
                await asyncio.wait_for(transport.connect(), timeout=20)
                # Room-state updates require a joined room.
                transport.set_muted(False)
                log.info("Voice call connected: %s", self.call_id)
                workers = [
                    ("audio-to-stt", self.send_audio(socket)),
                    ("stt-transcripts", self.read_transcripts(socket)),
                    ("answer-turns", self.answer_turns()),
                    ("speech-playout", self.speak_replies()),
                    ("video", self.send_video(source)),
                    ("camera-poll", self.update_camera()),
                    ("call-ended", self.done.wait()),
                ]
                if self.outbound:
                    workers.append(("outbound-greeting", self.greet_when_answered()))
                else:
                    self.turns.put_nowait(
                        (
                            f"call-{self.call_id}-greeting",
                            "The owner just joined this voice Relay call. Greet them warmly in one short sentence. "
                            "Do not invent camera observations or run tools for this greeting.",
                        )
                    )
                tasks = [asyncio.create_task(coro, name=name) for name, coro in workers]
                finished, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    if not task.cancelled() and (error := task.exception()) is not None:
                        # Provider exception bodies may contain private text.
                        # Record the failing stage, not transcripts or payloads.
                        log.warning(
                            "Call worker %s failed (%s)", task.get_name(), type(error).__name__
                        )
                    task.result()
                if self.failure:
                    raise self.failure
        finally:
            self.done.set()
            self.interrupt_speech()
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            transport.close()
            log.info("Voice call closed: %s", self.call_id)
