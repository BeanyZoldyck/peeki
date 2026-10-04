from types import SimpleNamespace

import httpx
import pytest

from agent import PeekiAgent
from peeki.server import create_app


@pytest.mark.parametrize("tool_name", ["set_camera", "forget_observations"])
async def test_agent_tracks_its_own_camera_or_forget_epoch(tool_name):
    agent = PeekiAgent.__new__(PeekiAgent)
    epoch = 7
    stored = []
    calls = 0

    async def api(method, path, **kwargs):
        nonlocal epoch
        if path == "/internal/history":
            return {
                "cached_reply": None,
                "history": [],
                "privacy_epoch": epoch,
                "timezone": "America/Detroit",
            }
        body = kwargs["json"]
        if path == "/internal/tools":
            epoch += 1
            return {"privacy_epoch": epoch, "camera_enabled": True}
        if path == "/internal/turn":
            assert body["privacy_epoch"] == epoch, "Own tool must not invalidate the final reply"
            stored.append(body)
            return {"ok": True}
        raise AssertionError(path)

    async def complete(messages, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "camera",
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "arguments": '{"enabled":true}'
                            if tool_name == "set_camera"
                            else '{"start":"2026-10-03T00:00:00Z","end":"2026-10-04T00:00:00Z"}',
                        },
                    }
                ],
            }, {}
        return {"role": "assistant", "content": "Done."}, {}

    agent.api = api
    agent.grok = SimpleNamespace(complete=complete)
    assert await agent.answer("owner", "test-turn", "Resume your camera") == "Done."
    assert stored[-1]["privacy_epoch"] == 8


async def test_relay_adapter_uses_server_tools_and_reuses_reply(settings):
    app = create_app(settings)
    sent = []
    model_calls = 0

    async def typing(*args):
        return None

    async def send(chat_id, body):
        sent.append((chat_id, body))
        return {"message_id": "test-message"}

    async def complete(messages, **kwargs):
        nonlocal model_calls
        model_calls += 1
        if model_calls == 1:
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "watch-call",
                        "type": "function",
                        "function": {
                            "name": "create_watch",
                            "arguments": '{"instruction":"Watch for a person"}',
                        },
                    }
                ],
            }, {}
        return {"role": "assistant", "content": "I’ll keep an eye out for a person."}, {}

    async with app.router.lifespan_context(app):
        agent = PeekiAgent.__new__(PeekiAgent)
        agent.server = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {settings.agent_token}"},
        )
        agent.owner = {"chat_id": "owner-chat"}
        agent.handle = "peeki"
        agent.grok = SimpleNamespace(complete=complete)
        agent.relay = SimpleNamespace(
            chats=SimpleNamespace(
                start_typing=typing, stop_typing=typing, messages=SimpleNamespace(send=send)
            )
        )
        event = {
            "event_id": "event-adapter",
            "event_type": "message.received",
            "data": {
                "direction": "inbound",
                "chat": {"id": "owner-chat", "is_group": False},
                "parts": [{"type": "text", "value": "Tell me when a person appears"}],
            },
        }
        try:
            await agent.on_event(event, None)
            await agent.on_event(event, None)
            job = (await agent.api("POST", "/internal/jobs/claim"))["job"]
            await agent.handle_job(job)
            # Simulate uncertain send/retry: reply and watch already exist in Neon.
            await agent.handle_job(job)
            assert model_calls == 2
            assert len(await app.state.runtime.db.watches()) == 1
            assert (
                sent[0][1]["message"]["idempotency_key"] == sent[1][1]["message"]["idempotency_key"]
            )
            assert sent[0][0] == "owner-chat"
            await agent.update(job, "complete", result={"sent": True})
            assert (await agent.api("POST", "/internal/jobs/claim"))["job"] is None
        finally:
            await agent.server.aclose()
