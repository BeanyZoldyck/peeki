import asyncio
import io
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from PIL import Image

from peeki.db import utcnow
from peeki.runtime import timestamp
from peeki.vision import VisionResult, WatchResult, decode_jpeg, difference


def jpeg(color="white"):
    out = io.BytesIO()
    Image.new("RGB", (640, 480), color).save(out, format="JPEG")
    return out.getvalue()


def test_difference_is_pixels_and_timestamp_is_timezone_aware():
    white, width, height = decode_jpeg(jpeg())
    black, *_ = decode_jpeg(jpeg("black"))
    assert (width, height) == (640, 480)
    assert difference(white, white) == 0
    assert difference(white, black) == 1
    assert timestamp("2026-10-03T10:00:00-04:00").hour == 14
    with pytest.raises(ValueError, match="timezone"):
        timestamp("2026-10-03T10:00:00")
    with pytest.raises(ValueError, match="JPEG"):
        decode_jpeg(b"not a jpeg")


async def test_ingest_order_clock_and_camera_pause(runtime):
    await runtime.ingest(jpeg(), "boot-one", 1, "2000-01-01T00:00:00Z")
    assert runtime.frame.clock_source == "server_clock_fallback"
    await runtime.ingest(jpeg("red"), "boot-one", 1)
    await runtime.ingest(jpeg("red"), "boot-one", 0)
    assert runtime.received_frames == 1
    await runtime.execute("set_camera", {"enabled": False})
    await runtime.ingest(jpeg(), "boot-one", 2)
    assert runtime.frame is None
    assert (await runtime.heartbeat())["camera_enabled"] is False
    await runtime.execute("set_camera", {"enabled": True})
    await runtime.ingest(jpeg(), "boot-two", 1)
    assert runtime.frame.key == "boot-two:1"


@pytest.mark.parametrize("flash_light", [False, True])
async def test_watch_transition_rearms_without_duplicate_notifications(runtime, flash_light):
    commands = asyncio.Queue()
    runtime.device_commands.add(commands)
    watch = await runtime.execute(
        "create_watch",
        {"instruction": "Tell me when a person appears", "flash_light": flash_light},
        "request-1",
    )
    again = await runtime.execute(
        "create_watch", {"instruction": "Tell me when a person appears"}, "request-1"
    )
    assert watch["id"] == again["id"]
    assert watch["flash_light"] is flash_light
    present = False
    event = False

    async def observe(*args):
        return VisionResult(
            description="A person near the doorway" if present else "An empty room",
            watches=[
                WatchResult(
                    watch_id=str(watch["id"]), condition_present=present, event_detected=event
                )
            ],
        ), {"total_tokens": 50}

    runtime.grok.observe = observe
    for sequence, (present, event) in enumerate(
        [(False, False), (True, True), (True, True), (False, False), (True, True)], start=1
    ):
        await runtime.ingest(jpeg(), "watch-test", sequence)
        runtime.last_torch -= 3  # Simulate the inference cadence without sleeping.
        await runtime.analyze(runtime.frame)
    pool = runtime.db.pool
    assert await pool.fetchval("SELECT count(*) FROM observations") == 5
    assert await pool.fetchval("SELECT count(*) FROM jobs WHERE kind='notify'") == 2
    assert commands.qsize() == (2 if flash_light else 0)
    assert await pool.fetchval("SELECT count(*) FROM inference_runs") == 5
    logs = await runtime.execute("search_observations", {"query": "doorway"})
    assert logs["count"] == 3
    assert all(row["observed_at"] for row in logs["observations"])


async def test_paused_watch_cancels_pending_and_blocks_inflight_alert(runtime):
    commands = asyncio.Queue()
    runtime.device_commands.add(commands)
    watch = await runtime.execute(
        "create_watch", {"instruction": "Person appears", "flash_light": True}, "request"
    )
    started, release = asyncio.Event(), asyncio.Event()

    async def observe(*args):
        started.set()
        await release.wait()
        return VisionResult(
            description="A person appears",
            watches=[
                WatchResult(watch_id=str(watch["id"]), condition_present=True, event_detected=True)
            ],
        ), {}

    runtime.grok.observe = observe
    await runtime.ingest(jpeg(), "pause-test", 1)
    task = asyncio.create_task(runtime.analyze(runtime.frame))
    await started.wait()
    await runtime.execute("set_watch", {"watch_id": str(watch["id"]), "enabled": False})
    release.set()
    await task
    assert await runtime.db.pool.fetchval("SELECT count(*) FROM jobs") == 0
    assert commands.empty()


async def test_durable_job_dedupe_and_expired_lease_recovery(runtime):
    first = await runtime.db.enqueue("relay", "relay:event1", {"event_id": "event1"})
    duplicate = await runtime.db.enqueue("relay", "relay:event1", {"event_id": "event1"})
    assert first and duplicate is None
    claimed = await runtime.db.claim()
    assert claimed["id"] == first and claimed["attempts"] == 1
    assert await runtime.db.claim() is None
    await runtime.db.pool.execute("UPDATE jobs SET lease_until=now()-interval '1 second'")
    reclaimed = await runtime.db.claim()
    assert reclaimed["id"] == first and reclaimed["attempts"] == 2
    assert reclaimed["lease_token"] != claimed["lease_token"]


async def test_forget_clears_logs_and_content_context(runtime):
    async def observe(*args):
        return VisionResult(description="A red backpack on the chair"), {}

    runtime.grok.observe = observe
    await runtime.ingest(jpeg("red"), "forget", 1)
    result = await runtime.analyze(runtime.frame)
    await runtime.db.turn("portal", "turn1", "assistant", "A red backpack on the chair")
    await runtime.db.enqueue("notify", "notification", {"description": result["description"]})
    await runtime.execute("save_observation", {"observation_id": result["observation_id"]})
    assert await runtime.db.pool.fetchval(
        "SELECT saved FROM observations WHERE id=$1", UUID(result["observation_id"])
    )
    now = utcnow()
    old_epoch = runtime.privacy_epoch
    forgotten = await runtime.execute(
        "forget_observations",
        {
            "start": (now - timedelta(hours=1)).isoformat(),
            "end": (now + timedelta(hours=1)).isoformat(),
        },
    )
    assert forgotten["deleted"] == 1
    assert not await runtime.db.history("portal")
    assert not await runtime.db.search()
    assert await runtime.db.pool.fetchval("SELECT payload FROM jobs") == {}
    assert runtime.previous is None and runtime.frame is None
    assert await runtime.db.pool.fetchval("SELECT count(*) FROM privacy_events") == 1
    with pytest.raises(RuntimeError, match="Memory changed"):
        await runtime.store_turn(
            "portal", "stale-reply", "assistant", "Forgotten backpack", old_epoch
        )


async def test_chat_tool_use_and_cached_response(runtime):
    calls = []

    async def complete(messages, **kwargs):
        calls.append(messages.copy())
        if len(calls) == 1:
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "tool-1",
                        "type": "function",
                        "function": {
                            "name": "create_watch",
                            "arguments": '{"instruction":"Watch for a visitor"}',
                        },
                    }
                ],
            }, {}
        return {"role": "assistant", "content": "I’ll keep an eye out for a visitor."}, {}

    runtime.grok.complete = complete
    request = str(uuid4())
    answer = await runtime.chat("portal", request, "Tell me when a visitor appears")
    assert "visitor" in answer
    assert len(await runtime.db.watches()) == 1
    assert calls[-1][-1]["role"] == "tool"
    assert await runtime.chat("portal", request, "Tell me when a visitor appears") == answer
    assert len(calls) == 2
    assert len(await runtime.db.history("portal")) == 2
