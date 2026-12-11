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
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
from relaymessenger import Relay
from relaymessenger.errors import RelayAPIError
from relaymessenger.websocket import run_websocket

from peeki.brain import RELAY_TOOLS, TOOLS, respond
from peeki.calls import PeekiCall, synthesize
from peeki.config import ROOT, Settings
from peeki.snapshots import signed_url
from peeki.vision import Claude

log = logging.getLogger("peeki.agent")
# Shown in the Relay chat header while a slow tool runs.
ACTIVITY = {
    "get_current_view": ("👀", "Taking a look"),
    "search_observations": ("📖", "Remembering"),
    "send_photo": ("📸", "Taking a photo"),
}
BUTTONS = (
    "Alert and recap cards carry reply buttons. Act on tapped_button.id: "
    "show:<observation_id> = send_photo, then say what you see; flash = flash_light; "
    "call:<observation_id> = call_owner; pause:<watch_id> = set_watch enabled=false for that id; "
    "save:<observation_id> = save_observation for that id; "
    "rfid:camera:<uid> or rfid:away:<uid> = set_rfid_tag with that uid and action."
)
RFID_HELP = (
    "Peeki's RFID reader. tap=camera: the privacy card just toggled the camera (camera_enabled "
    "is the new state). tap=leaving: the away tag marked the owner out; the next tap welcomes "
    "them home with a recap. tap=unknown: a new card; ask what it should do. Buttons offer a "
    "camera on/off switch or a leaving & home tag."
)


def clip(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def highlights(observations, limit=10):
    """Deterministic recap picks, so a retried send has the same cards."""
    chosen = [o for o in observations if o.get("has_snapshot")] or observations
    chosen = [o for o in chosen if o.get("change_description")] or chosen
    chosen = sorted(chosen, key=lambda o: o["observed_at"])
    if len(chosen) > limit:
        step = len(chosen) / limit
        chosen = [chosen[int(index * step)] for index in range(limit)]
    return chosen


class PeekiAgent:
    def __init__(self):
        self.settings = Settings()
        self.relay = Relay(os.environ["RELAY_AGENT_TOKEN"])
        self.llm = Claude(self.settings)
        self.call_llm = Claude(replace(self.settings, model=self.settings.call_model))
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
        # Why Peeki rang, by call ID, for the greeting once the owner picks up.
        self.outbound = {}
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
        # Model and Relay sends happen in work(), never in the ACK path.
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
        if call.get("status") == "in-progress" and call_id in self.calls:
            self.calls[call_id].answered.set()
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
        outbound = (call.get("from") or {}).get("kind") == "agent"
        session = PeekiCall(self, call_id, call["chat_id"], outbound=outbound)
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

    async def answer(self, chat_id, request_id, text, context=None, llm=None, on_delta=None):
        # Calls and text share history; serialize turns to preserve follow-ups.
        if not hasattr(self, "turn_lock"):
            self.turn_lock = asyncio.Lock()
        async with self.turn_lock:
            return await self._answer(chat_id, request_id, text, context, llm, on_delta)

    async def _answer(self, chat_id, request_id, text, context=None, llm=None, on_delta=None):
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
            async with self.activity(chat_id, name):
                if name == "send_photo":
                    return await self.send_photo(chat_id, request_id)
                result = await self.api(
                    "POST",
                    "/internal/tools",
                    json={"name": name, "arguments": arguments, "request_id": request_id},
                )
            if name in ("forget_observations", "set_camera") and "privacy_epoch" in result:
                epoch = result["privacy_epoch"]
            return result

        reply = await respond(
            llm or self.llm,
            execute,
            state["history"],
            text,
            state["timezone"],
            context,
            tools=TOOLS + RELAY_TOOLS,
            on_delta=on_delta,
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

    @contextlib.asynccontextmanager
    async def activity(self, chat_id, tool_name):
        # Best effort: a missing status line must never fail the tool itself.
        activity_id = None
        if tool_name in ACTIVITY:
            emoji, text = ACTIVITY[tool_name]
            with contextlib.suppress(Exception):
                started = await self.relay.chats.set_activity(chat_id, text=text, emoji=emoji)
                activity_id = started["activity"]["id"]
        try:
            yield
        finally:
            if activity_id:
                with contextlib.suppress(Exception):
                    await self.relay.chats.clear_activity(chat_id, activity_id=activity_id)

    async def send(self, chat_id, parts, key):
        return await self.relay.chats.messages.send(
            chat_id, {"message": {"parts": parts, "idempotency_key": key}}
        )

    async def send_card(self, chat_id, text, card, key):
        try:
            return await self.send(chat_id, [{"type": "text", "value": text}, card], key)
        except RelayAPIError as exc:
            if exc.status not in (400, 422):
                raise
            # An unreachable picture link must not swallow the alert itself.
            log.warning("Relay refused a card (code %s); sending text", exc.code)
            return await self.send(chat_id, [{"type": "text", "value": text}], f"{key}-text")

    async def upload(self, allocation, data):
        # The SDK uploads with urllib, whose default User-Agent the upload host
        # refuses with 403; the same presigned PUT succeeds through httpx.
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.put(
                allocation["upload_url"], content=data, headers=allocation["required_headers"]
            )
        if not response.is_success:
            raise RelayAPIError(
                f"Relay attachment upload failed with HTTP {response.status_code}.",
                status=response.status_code,
            )

    async def send_photo(self, chat_id, request_id):
        for _ in range(12):
            # The request also switches the camera to fast live uploads.
            response = await self.server.get("/internal/camera/call.jpg", timeout=5)
            if response.status_code == 200:
                break
            if response.status_code != 404:
                response.raise_for_status()
            await asyncio.sleep(0.5)
        else:
            return {"error": "No fresh camera frame; the camera may be paused or offline"}
        jpeg = response.content
        try:
            upload = await self.relay.attachments.create(
                filename="peeki.jpg", content_type="image/jpeg", size_bytes=len(jpeg)
            )
            await self.upload(upload, jpeg)
            await self.send(
                chat_id,
                [{"type": "media", "attachment_id": upload["attachment_id"]}],
                f"photo-{request_id}",
            )
        except RelayAPIError as exc:
            # A retried turn re-uploads; the first photo under this key already arrived.
            if exc.status != 409:
                # Report to the model instead of failing the turn, which would retry
                # the whole job and take another photo each time.
                log.warning("Photo send failed (HTTP %s)", exc.status)
                return {"error": "The photo couldn't be sent to Relay; nothing was delivered"}
        return {"sent": True, "observed_at": response.headers.get("x-observed-at")}

    async def send_voice_memo(self, chat_id, text):
        if not (self.settings.voice_alerts and self.settings.elevenlabs_key):
            return
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                audio = await synthesize(client, self.settings, text)
            upload = await self.relay.attachments.create(
                filename="peeki.mp3",
                content_type="audio/mpeg",
                size_bytes=len(audio),
                duration_ms=len(audio) * 8 // 128,  # mp3_44100_128 is 128 kbit/s.
            )
            await self.upload(upload, audio)
            await self.relay.chats.send_voicememo(chat_id, attachment_id=upload["attachment_id"])
        except Exception as exc:
            # The card already carries the alert; the memo is a bonus.
            log.warning("Voice memo unavailable (%s)", type(exc).__name__)

    def owner_chat(self):
        chat_id = self.owner.get("chat_id")
        if not chat_id:
            raise RuntimeError("Set owner.json with the owner's Relay chat_id")
        return chat_id

    async def notify(self, job):
        payload = job["payload"]
        chat_id = self.owner_chat()
        reply = await self.answer(
            chat_id,
            job["dedupe_key"],
            "Tell me briefly about the new event matching my watch. Use the supplied observation and its time; do not inspect the camera again.",
            payload,
        )
        await self.update(job, "check")
        for session in self.calls.values():
            session.announce(f"alert-{job['dedupe_key']}", payload)
        observation_id = payload["observation_id"]
        card = {
            "type": "rich_card",
            "title": clip(payload["instruction"], 200),
            "description": clip(payload.get("change_description") or payload["description"], 600),
            "suggestions": [
                {"type": "reply", "label": "Show me", "id": f"show:{observation_id}"},
                {"type": "reply", "label": "Flash light", "id": "flash"},
                {"type": "reply", "label": "Call me", "id": f"call:{observation_id}"},
                {"type": "reply", "label": "Pause this watch", "id": f"pause:{payload['watch_id']}"},
            ],
        }
        if payload.get("snapshot"):
            url = signed_url(self.settings, observation_id, payload["observed_at"])
            card["media"] = {"type": "image", "url": url, "height": "tall"}
        sent = await self.send_card(chat_id, reply, card, job["dedupe_key"])
        # A live call already says it aloud, and a call_me watch is about to ring.
        if not self.calls and not payload.get("call_me"):
            await self.send_voice_memo(chat_id, reply)
        return {"sent": True, "relay_result": sent}

    async def ring_owner(self, job):
        payload = job["payload"]
        chat_id = self.owner_chat()
        if self.call_tasks:
            return {"rang": False, "reason": "already on a call; the alert is announced there"}
        stamp = payload.get("observed_at") or payload.get("requested_at")
        if stamp and (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds() > 180:
            # Never ring someone about something long past, e.g. after the agent was down.
            return {"rang": False, "reason": "stale"}
        try:
            created = await self.relay.calls.create(
                chat_id, to=[self.owner["handle"]], idempotency_key=job["dedupe_key"][:255]
            )
        except RelayAPIError as exc:
            if exc.status in (403, 422, 503):
                log.warning("Relay declined Peeki's call (code %s)", exc.code)
                return {"rang": False, "reason": f"relay_{exc.code}"}
            raise
        call_id = created["call"]["id"]
        self.outbound[call_id] = payload
        return {"rang": True, "call_id": call_id}

    async def send_digest(self, job):
        payload = job["payload"]
        chat_id = self.owner_chat()
        found = await self.api(
            "POST",
            "/internal/tools",
            json={
                "name": "search_observations",
                "arguments": {"start": payload["start"], "end": payload["end"], "limit": 100},
                "request_id": job["dedupe_key"],
            },
        )
        observations = found["observations"]
        if not observations and payload.get("scheduled"):
            return {"sent": False, "reason": "no memories today"}
        prompt = (
            "I just tapped my away tag to say I'm home. Welcome me back, then recap what happened "
            "while I was away in three or four short sentences."
            if payload.get("welcome_home")
            else "Send me a warm recap of my day so far in three or four short sentences."
        )
        reply = await self.answer(
            chat_id,
            job["dedupe_key"],
            prompt + " Use the memories in task context with local times, and be honest about "
            "gaps. No tools needed.",
            {
                "recap_range": {"start": payload["start"], "end": payload["end"]},
                "memories": [
                    {
                        "observed_at": o["observed_at"],
                        "description": clip(o["description"], 300),
                        "change": clip(o["change_description"], 200),
                    }
                    for o in sorted(observations, key=lambda o: o["observed_at"])
                ],
            },
        )
        await self.update(job, "check")
        zone = ZoneInfo(self.settings.timezone)
        cards = []
        for o in highlights(observations):
            card = {
                "title": datetime.fromisoformat(o["observed_at"]).astimezone(zone).strftime("%-I:%M %p"),
                "description": clip(o["change_description"] or o["description"], 280),
                "suggestions": [{"type": "reply", "label": "Save this", "id": f"save:{o['id']}"}],
            }
            if o.get("has_snapshot"):
                url = signed_url(self.settings, o["id"], o["observed_at"])
                card["media"] = {"type": "image", "url": url, "height": "medium"}
            cards.append(card)
        if len(cards) >= 2:
            sent = await self.send_card(
                chat_id, reply, {"type": "carousel", "cards": cards}, job["dedupe_key"]
            )
        elif cards:
            sent = await self.send_card(
                chat_id, reply, {"type": "rich_card", **cards[0]}, job["dedupe_key"]
            )
        else:
            sent = await self.send(chat_id, [{"type": "text", "value": reply}], job["dedupe_key"])
        return {"sent": True, "cards": len(cards), "relay_result": sent}

    async def tap(self, job):
        payload = job["payload"]
        chat_id = self.owner_chat()
        reply = await self.answer(
            chat_id,
            job["dedupe_key"],
            "Tell me in one short sentence about this tap on your RFID reader, using tap in "
            "task context. No tools needed.",
            {"tap": payload, "rfid": RFID_HELP},
        )
        await self.update(job, "check")
        if payload["tap"] != "unknown":
            return await self.send(chat_id, [{"type": "text", "value": reply}], job["dedupe_key"])
        uid = payload["uid"]
        card = {
            "type": "rich_card",
            "title": uid,
            "suggestions": [
                {"type": "reply", "label": "Camera on/off", "id": f"rfid:camera:{uid}"},
                {"type": "reply", "label": "Leaving & home", "id": f"rfid:away:{uid}"},
            ],
        }
        return await self.send_card(chat_id, reply, card, job["dedupe_key"])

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
            return await self.notify(job)
        if job["kind"] == "call":
            return await self.ring_owner(job)
        if job["kind"] == "digest":
            return await self.send_digest(job)
        if job["kind"] == "tap":
            return await self.tap(job)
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
        tapped = next(
            (p for p in data.get("parts", []) if p.get("type") == "suggestion_response"), None
        )
        # Dispatch a card button on its id, never on the label text.
        context = (
            {"tapped_button": {"id": str(tapped.get("id", ""))[:300]}, "buttons": BUTTONS}
            if tapped
            else None
        )
        await self.relay.chats.start_typing(chat_id)
        try:
            reply = await self.answer(chat_id, payload["event_id"], text, context)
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
            hello, _ = await self.llm.complete(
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
            await self.llm.close()
            await self.call_llm.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(PeekiAgent().run())
