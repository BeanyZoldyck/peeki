"""Peeki's Relay process. Camera, tools and durable jobs live on the Peeki server.

Run one copy: uv run agent.py
The portal debug chat uses the same brain/tool definitions without a Relay connection.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
from dataclasses import replace

import httpx
from relaymessenger import Relay
from relaymessenger.websocket import run_websocket

from peeki.brain import respond
from peeki.calls import PeekiCall
from peeki.config import ROOT, Settings
from peeki.vision import Grok

log = logging.getLogger("peeki.agent")


class PeekiAgent:
    def __init__(self):
        self.settings = Settings()
        self.relay = Relay(os.environ["RELAY_AGENT_TOKEN"])
        self.grok = Grok(self.settings)
        self.call_grok = Grok(replace(self.settings, model=self.settings.call_model))
        self.server = httpx.AsyncClient(
            base_url=os.getenv("PEEKI_SERVER_URL", "http://127.0.0.1:8000"),
            headers={"Authorization": f"Bearer {self.settings.agent_token}"},
            timeout=180,
        )
        self.handle = "peeki"
        self.owner = {}
        self.calls = {}
        self.call_tasks = {}
        self.call_revisions = {}
        self.turn_lock = asyncio.Lock()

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
        if event.get("event_type", "").startswith("call."):
            await self.handle_call_event(event)

    async def handle_call_event(self, event):
        call = event.get("data", {}).get("call", {})
        call_id = call.get("id")
        if not call_id:
            return
        revision = call.get("revision", 0)
        if revision <= self.call_revisions.get(call_id, -1):
            return
        self.call_revisions[call_id] = revision
        if call.get("status") not in ("ringing", "in-progress"):
            if call_id in self.calls:
                self.calls[call_id].done.set()
            if call_id in self.call_tasks:
                self.call_tasks[call_id].cancel()
            return
        if call.get("status") != "ringing" or call_id in self.call_tasks:
            return
        if (
            call.get("chat_id") != self.owner.get("chat_id")
            or not self.settings.elevenlabs_key
            or self.call_tasks
        ):
            # Do not disclose a private device to another chat or join twice.
            await self.relay.calls.end(call_id)
            return
        session = PeekiCall(self, call_id, call["chat_id"])
        self.calls[call_id] = session

        async def run_call():
            try:
                await session.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Call failed (%s)", type(exc).__name__)
            finally:
                self.calls.pop(call_id, None)
                self.call_tasks.pop(call_id, None)
                with contextlib.suppress(Exception):
                    await self.relay.calls.end(call_id)

        self.call_tasks[call_id] = asyncio.create_task(run_call())

    async def on_full_sync(self, context):
        # Do not falsely acknowledge a canonical sync we have not rebuilt.
        log.error("Relay requested full sync; automatic full-sync recovery is not implemented")
        raise RuntimeError("Relay full sync requires canonical chat recovery")

    async def answer(self, chat_id, request_id, text, context=None, grok=None):
        # Calls and text share history; serialize turns to preserve follow-ups.
        if not hasattr(self, "turn_lock"):
            self.turn_lock = asyncio.Lock()
        async with self.turn_lock:
            return await self._answer(chat_id, request_id, text, context, grok)

    async def _answer(self, chat_id, request_id, text, context=None, grok=None):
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
            if name in ("forget_observations", "set_camera") and "privacy_epoch" in result:
                epoch = result["privacy_epoch"]
            return result

        reply = await respond(
            grok or self.grok, execute, state["history"], text, state["timezone"], context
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
                        "content": "Introduce yourself as Peeki, a playful little camera companion, to your owner in one short sentence.",
                    }
                ]
            )
            greeting = hello["content"]
            # Relay keeps idempotency keys, and the greeting is regenerated on
            # every start, so a fixed key would collide with different content.
            # Deriving the key from the text keeps retries idempotent while
            # allowing a fresh greeting when owner.json was never written.
            digest = hashlib.sha256(greeting.encode("utf-8")).hexdigest()[:12]
            sent = await self.relay.messages.create(
                to=[owner_handle],
                message={
                    "parts": [{"type": "text", "value": greeting}],
                    "idempotency_key": f"hello-{self.handle}-{digest}",
                },
            )
            self.owner = {"handle": owner_handle, "chat_id": sent["chat_id"]}
            owner_file.write_text(json.dumps(self.owner))
        log.info("Peeki online as @%s", self.handle)
        log.info(
            "Relay calls available: %s; ElevenLabs speech configured: %s",
            me.get("calls_enabled", False),
            bool(self.settings.elevenlabs_key),
        )
        worker = asyncio.create_task(self.work())
        try:
            await run_websocket(
                self.relay.base_url,
                os.environ["RELAY_AGENT_TOKEN"],
                on_event=self.on_event,
                on_full_sync=self.on_full_sync,
            )
        finally:
            call_tasks = list(self.call_tasks.values())
            for task in call_tasks:
                task.cancel()
            await asyncio.gather(*call_tasks, return_exceptions=True)
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
            await self.server.aclose()
            await self.grok.close()
            await self.call_grok.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(PeekiAgent().run())
