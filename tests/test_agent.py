from types import SimpleNamespace

import httpx

from agent import PeekiAgent
from peeki.server import create_app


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
