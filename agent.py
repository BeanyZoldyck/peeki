"""Peeki's Relay process. Camera, tools and durable jobs live on the Peeki server.

Run one copy: uv run agent.py
The portal debug chat uses the same brain/tool definitions without a Relay connection.
"""

import asyncio
import contextlib
import json
import logging
import os

import httpx
from relaymessenger import Relay
from relaymessenger.websocket import run_websocket

from peeki.brain import respond
from peeki.config import ROOT, Settings
from peeki.vision import Grok

log = logging.getLogger("peeki.agent")


class PeekiAgent:
    def __init__(self):
        self.settings = Settings()
        self.relay = Relay(os.environ["RELAY_AGENT_TOKEN"])
        self.grok = Grok(self.settings)
        self.server = httpx.AsyncClient(
            base_url=os.getenv("PEEKI_SERVER_URL", "http://127.0.0.1:8000"),
            headers={"Authorization": f"Bearer {self.settings.agent_token}"},
            timeout=180,
        )
        self.handle = "peeki"
        self.owner = {}

    async def api(self, method, path, **kwargs):
        response = await self.server.request(method, path, **kwargs)
        if response.is_error:
            try:
                detail = response.json().get("detail", "Server request failed")
            except ValueError:
                detail = "Server request failed"
            raise RuntimeError(f"Peeki server ({response.status_code}): {detail}")
        return response.json()

    async def on_event(self, event, context):
        # Callback returns only after a unique event is committed in Neon.
        # Grok and Relay sends happen in work(), never in the ACK path.
        await self.api("POST", "/internal/relay/events", json=event)

    async def on_full_sync(self, context):
        # Do not falsely acknowledge a canonical sync we have not rebuilt.
        log.error("Relay requested full sync; automatic full-sync recovery is not implemented")
        raise RuntimeError("Relay full sync requires canonical chat recovery")

    async def answer(self, chat_id, request_id, text, context=None):
        state = await self.api(
            "GET", "/internal/history", params={"chat_id": chat_id, "request_id": request_id}
        )
        if state["cached_reply"]:
            return state["cached_reply"]
        epoch = state["privacy_epoch"]
        await self.api(
            "POST",
            "/internal/turn",
            json={
                "chat_id": chat_id,
                "request_id": request_id,
                "role": "user",
                "content": text,
                "privacy_epoch": epoch,
            },
        )

        async def execute(name, arguments):
            nonlocal epoch
            result = await self.api(
                "POST",
                "/internal/tools",
                json={"name": name, "arguments": arguments, "request_id": request_id},
            )
            if name == "forget_observations" and "privacy_epoch" in result:
                epoch = result["privacy_epoch"]
            return result

        reply = await respond(
            self.grok, execute, state["history"], text, state["timezone"], context
        )
        await self.api(
            "POST",
            "/internal/turn",
            json={
                "chat_id": chat_id,
                "request_id": request_id,
                "role": "assistant",
                "content": reply,
                "privacy_epoch": epoch,
            },
        )
        return reply

    async def update(self, job, action, **kwargs):
        return await self.api(
            "POST",
            f"/internal/jobs/{job['id']}",
            json={
                "lease_token": job["lease_token"],
                "action": action,
                **kwargs,
            },
        )

    async def renew(self, job):
        while True:
            await asyncio.sleep(15)
            await self.update(job, "renew")

    async def handle_job(self, job):
        payload = job["payload"]
        if job["kind"] == "notify":
            chat_id = self.owner.get("chat_id")
            if not chat_id:
                raise RuntimeError("Set owner.json with the owner's Relay chat_id")
            reply = await self.answer(
                chat_id,
                job["dedupe_key"],
                "Tell me briefly about the new event matching my watch. Use the supplied observation and its time; do not inspect the camera again.",
                payload,
            )
            await self.update(job, "check")
            sent = await self.relay.chats.messages.send(
                chat_id,
                {
                    "message": {
                        "parts": [{"type": "text", "value": reply}],
                        "idempotency_key": job["dedupe_key"],
                    }
                },
            )
            return {"sent": True, "relay_result": sent}
        if payload.get("event_type") != "message.received":
            return {"ignored": True}
        data = payload["data"]
        if data.get("direction") != "inbound" or data.get("is_system_message"):
            return {"ignored": True}
        chat_id = data["chat"]["id"]
        # Single-owner device: other chats cannot access its camera or memories.
        if chat_id != self.owner.get("chat_id"):
            return {"ignored": True, "reason": "not the paired owner chat"}
        text = "\n".join(p["value"] for p in data.get("parts", []) if p.get("type") == "text")
        if not text or (data["chat"].get("is_group") and f"@{self.handle}" not in text):
            return {"ignored": True}
        await self.relay.chats.start_typing(chat_id)
        try:
            reply = await self.answer(chat_id, payload["event_id"], text)
            await self.update(job, "check")
            sent = await self.relay.chats.messages.send(
                chat_id,
                {
                    "message": {
                        "parts": [{"type": "text", "value": reply}],
                        "idempotency_key": f"reply-{payload['event_id']}",
                    }
                },
            )
            return {"sent": True, "relay_result": sent}
        finally:
            with contextlib.suppress(Exception):
                await self.relay.chats.stop_typing(chat_id)

    async def work(self):
        while True:
            job = None
            renewer = None
            try:
                result = await self.api("POST", "/internal/jobs/claim")
                job = result["job"]
                if not job:
                    await asyncio.sleep(2)
                    continue
                renewer = asyncio.create_task(self.renew(job))
                result = await self.handle_job(job)
                await self.update(job, "complete", result=result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Agent job failed (%s)", type(exc).__name__)
                if job:
                    with contextlib.suppress(Exception):
                        await self.update(job, "retry", error=type(exc).__name__)
                await asyncio.sleep(3)
            finally:
                if renewer:
                    renewer.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await renewer

    async def run(self):
        if not self.settings.agent_token:
            raise RuntimeError("Set PEEKI_AGENT_TOKEN on the server and agent")
        me = await self.relay.me.retrieve()
        self.handle = me["handle"]
        owner_file = ROOT / "owner.json"
        if owner_file.exists():
            self.owner = json.loads(owner_file.read_text())
        elif me.get("owner_people"):
            owner_handle = me["owner_people"][0]["handle"]
            hello, _ = await self.grok.complete(
                [
                    {
                        "role": "user",
                        "content": "Introduce yourself as Peeki, a playful little camera bear, to your owner in one short sentence.",
                    }
                ]
            )
            sent = await self.relay.messages.create(
                to=[owner_handle],
                message={
                    "parts": [{"type": "text", "value": hello["content"]}],
                    "idempotency_key": f"hello-{self.handle}",
                },
            )
            self.owner = {"handle": owner_handle, "chat_id": sent["chat_id"]}
            owner_file.write_text(json.dumps(self.owner))
        log.info("Peeki online as @%s", self.handle)
        worker = asyncio.create_task(self.work())
        try:
            await run_websocket(
                self.relay.base_url,
                os.environ["RELAY_AGENT_TOKEN"],
                on_event=self.on_event,
                on_full_sync=self.on_full_sync,
            )
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
            await self.server.aclose()
            await self.grok.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(PeekiAgent().run())
