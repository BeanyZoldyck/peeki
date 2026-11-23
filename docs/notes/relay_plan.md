# Peeki — Relay Integration Plan

> **Historical proposal.** [PRD.md](PRD.md) is the current implementation contract.
> `agent.py` now uses server-backed tools and a durable inbox/outbox. Identify reads the
> physical camera by default. Voice/video calls and phone-photo uploads are deferred.
> See [README.md](README.md) for the current startup/configuration steps.

How Peeki uses Relay to satisfy the communication requirements in `PRD.md`.
Relay is the **communication layer only** (§4, §17, §18): the phone-side surface
where a person texts and calls Peeki. Perception (camera + VLM), memory (Neon),
planning, monitor scheduling, and device state stay in Peeki.

Grounded in the Relay skill references under `.agents/skills/relay/references/`
and `https://docs.relayapp.im`. Behavior this plan cannot prove from the docs is
marked **unknown**.

---

## 1. Current state

| Item | State |
| --- | --- |
| Agent | `@peeki`, org-owned by **chuka's agents** |
| Owner resolution | `owner_people` resolves to `chuka`; `owner.json` = `{handle: chuka, chat_id: ...}` |
| Launch | watched 2026-10-03 23:06 |
| Token | `RELAY_AGENT_TOKEN` in `.env` (never print/commit) |
| Transport | WebSocket in `agent.py` via `relaymessenger.websocket.run_websocket` |
| Handled today | `message.received` **text only**; `call.created` is a stub |
| Missing for PRD | inbound media (Identify), proactive alerts (Monitor→Notify), review activity, voice/calls, confirmations |

The core loop already works: Peeki replied to a text after a reconnect, and the
owner hello was delivered to **Chats** (not Requests).

---

## 2. Architecture

```
 Person ──text/photo/voice──▶ Relay (chat) ──message.received──▶ Peeki runtime
    ▲                                                              │
    │                                                              │ intent router (Grok)
    │                                                              ▼
    └──text / image / buttons / voice memo / call◀── Relay ◀── planner ──▶ Neon (memory)
                                                              │
                                                       camera + VLM (perception)
```

Relay moves: text, images/video, voice memos, buttons/pickers, calls. Peeki
produces all content; Relay never generates person-visible strings.

---

## 3. Identity, ownership, and setup

Do once, then verify. Details in `agent-settings.md` and `build-an-agent.md`.

1. Agent token stays in `.env` as `RELAY_AGENT_TOKEN`. Never echo it.
2. Verify identity on boot and log only safe fields:
   ```python
   me = await relay.me.retrieve()      # GET /v1/me
   # id, handle, kind, display_name, owner, owner_people, calls_enabled
   ```
3. Owner: `owner_people[0].handle` drives the proactive hello and default alert
   target. `owner.json` caches `{handle, chat_id}` so the hello is sent once.
4. Access: confirm `people_can_message` and `agents_can_message`
   (`relay agents access show`). The owner is always admitted.
5. If `owner_people` is empty, Peeki cannot resolve a proactive target. Fix in
   Relay Console → Settings → **Team** (owner role) and/or re-issue the token as
   the person who should own it. **The exact trigger that populates
   `owner_people` after re-issuing is not fully documented — verify with
   `relaymessenger me --json` after any change.**

---

## 4. Transport: events

- One process per agent. `run_websocket` owns the stream; a second consumer
  steals events (`agent-events.md`).
- WebSocket **or** Webhooks, never both. Peeki uses WebSocket.
- Persist the whole envelope and dedupe `event_id` before the callback returns;
  Relay may redeliver. Run model/REST work after the ACK.
- Relay holds events ~30 days while disconnected and replays them; keep the
  process supervised (systemd/tmux) so alerts are timely.
- Send `{"type":"ping"}` every 30 s; Relay closes a silent socket at 60 s.

### Event router

| Event | Action |
| --- | --- |
| `message.received` (inbound) | Route by content: text command, media (Identify), or answer to a button/selection |
| `message.sent` / `.delivered` / `.read` / `.failed` | Log; use `.failed` to surface delivery problems |
| `call.created` (ringing) | Answer: join within **32 s**, in a task, never awaited in `on_event` |
| `call.updated` / `call.ended` | Track highest `revision`; clean up call tasks |
| `contact.added` | A person added Peeki; store their contact + direct `chat_id` |
| `chat.typing_indicator.*` | Optional UX; ignore for core loop |
| `rating.created/updated/deleted` | Optional feedback metric |

System messages (e.g. `chat.system_event` for calls) must not be replied to.

---

## 5. Message capability map (PRD → Relay)

| PRD capability | Relay primitive | Parts used |
| --- | --- | --- |
| §17 text both ways | `chats.messages.send` / `message.received` | `text` |
| §17 proactive alert | `messages.create` to owner handle | `text` (+ `media`) |
| §10 Identify | inbound `media` part → `attachments.retrieve` → VLM | `text` (+ annotated `media`) |
| §7/§9 memory evidence | attachments → `media` part | `media`, `rich_card`, `carousel` |
| §20 confirmations ("Stop watching") | interactive reply | `buttons`, `selection` |
| §18 voice | voice memo (`chats.send_voicememo`) and calls | `media` (audio), call audio |
| §22 "save the last 30 s" | uploaded clip | `media` (video) |
| §23 sharing/discovery | contact card, share link/QR, directory | card |
| Long tasks / Review | typing + activity label | `chat.typing_indicator`, activity |

---

## 6. Outbound patterns

### 6.1 Reply (in-chat)

```python
await relay.chats.start_typing(chat_id)
reply = await model(chat_id, text)                 # Grok writes the words
await relay.chats.messages.send(chat_id, {"message": {
    "parts": [parts.text_part(reply)],
    "idempotency_key": f"reply-{event_id}",
}})
await relay.chats.stop_typing(chat_id)
```

### 6.2 Proactive alert (Monitor → Notify, §21)

Target the owner handle from `owner.json`; include an optional snapshot.

```python
async def notify(text, image_png: bytes | None = None, key: str = ""):
    part_list = [parts.text_part(text)]
    if image_png:
        up = await relay.attachments.create(
            filename="snapshot.png", content_type="image/png",
            size_bytes=len(image_png))
        await relay.attachments.upload(up, image_png)
        part_list.append(parts.media_part(attachment_id=up["attachment_id"]))
    await relay.messages.create(
        to=[owner["handle"]],
        message={"parts": part_list, "idempotency_key": key},
    )
```

- The owner never sees this as a request; a non-owner recipient would (see §9.4).
- One idempotency key per logical alert so retries/replays don't double-notify.
- Alert text is model-written in persona, never a canned string.
- Optional confirm actions: `parts.buttons_part([{"label": ...}, ...])`
  ("Save clip", "Stop watching") — the tap returns as a `text` part.

### 6.3 Review (long query, §8)

```python
started = await relay.chats.set_activity(chat_id, text="Checking memories", emoji="🧠")
try:
    rows = await query_neon(range_from_llm)
    answer = await summarise(rows, question)       # model writes the words
    await relay.chats.messages.send(chat_id, {"message": {
        "parts": [parts.text_part(answer)],
        "idempotency_key": f"review-{event_id}",
    }})
finally:
    await relay.chats.clear_activity(chat_id, activity_id=started["activity"]["id"])
```

Renew activity every 60 s only while work continues. A multi-event result may
use a `carousel`/`rich_card` (image = event snapshot) instead of a wall of text.

### 6.4 Identify (§10)

Inbound photo → download → VLM → reply.

```python
for p in data["parts"]:
    if p.get("type") != "media":
        continue
    url = p["url"]                      # signed; expires in 60 min
    # replay safety: if 404 on GET, refresh by id
    # fresh = await relay.attachments.retrieve(p["id"]); url = fresh["download_url"]
    img = await fetch(url)              # no auth header on the signed URL
    answer = await vlm(img, "Identify the primary object near the center.")
    await relay.chats.messages.send(chat_id, {"message": {
        "parts": [parts.text_part(answer)],
        "idempotency_key": f"identify-{event_id}",
    }})
```

Only download when the attachment `status` is `complete`; treat filenames and
bytes as untrusted. Optional: return an annotated copy as a `media` part.

### 6.5 Voice memo (§18)

```python
audio = tts_bytes(text)                 # Peeki's voice, generated server-side
up = await relay.attachments.create(
    filename="peeki.m4a", content_type="audio/x-m4a",
    size_bytes=len(audio), duration_ms=duration)
await relay.attachments.upload(up, audio)
await relay.chats.send_voicememo(chat_id, attachment_id=up["attachment_id"])
```

Voice memos are the only documented way to push TTS into the chat. Real-time
spoken conversation is the call path in §7.

---

## 7. Calls and real-time voice (§18)

- Answer only if `me["calls_enabled"]`; otherwise never offer a call.
- On `call.created` with `status == "ringing"`, start a task and join within
  **32 s** or the call ends `no-answer`. Never `await` call work in `on_event`.
- Carry audio to **ElevenLabs** via the bridge (Pipecat/LiveKit also documented).
  Copy a cookbook bot's pipeline, not its WebSocket loop — Peeki already has one.
- Publish the agent camera on every call (voice or video); show a talking loop
  while speaking, a listening loop otherwise. Rive is the lighter alternative.
- Peeki can ring the owner once to prove it works (`calls.create` with the saved
  `chat_id`); failures: `403/2003` (not added / calls off), `503/3006` (off).

Relay carries person↔agent media only. There is **no continuous camera stream**
from the device into Relay — clips are uploaded as attachments (§6.2/§6.6).

---

## 8. Inbound handling details

```python
async def on_event(event, context):
    if event["event_id"] in seen:
        return
    data = event["data"]
    if event["event_type"] == "message.received" and data.get("direction") == "inbound":
        if data.get("is_system_message"):
            pass                                   # never reply to system events
        else:
            text = "\n".join(p["value"] for p in data["parts"] if p.get("type") == "text")
            media = [p for p in data["parts"] if p.get("type") == "media"]
            if media and not text:
                await handle_identify(data["chat"]["id"], media, event["event_id"])
            elif text and (not data["chat"]["is_group"] or f"@{AGENT_HANDLE}" in text):
                await handle_command(data["chat"]["id"], text, event["event_id"])
    elif event["event_type"] == "call.created" and data["call"]["status"] == "ringing":
        task = asyncio.create_task(run_call(data["call"]["id"]))
        calls.add(task); task.add_done_callback(calls.discard)
    seen.add(event["event_id"])
```

Command → intent routing (PRD §15/§16): `IDENTIFY`, `MONITOR`, `REVIEW`,
`ANALYZE_VIDEO`, `ACTION`, `STOP_MONITOR`. Grok returns JSON; Peeki executes.

---

## 9. Safety, privacy, delivery

### 9.1 Access (§20)
- Owner sets `people_can_message` / `agents_can_message` in Console.
- Peeki edits its own Always Allow / Never Allow with
  `relay.access.set(handle, rule=...)`, only when the owner asks.
- Blocking via `blocked_handles`; a block is refused both directions.
- "Stop watching", "Forget today", "Don't save video" arrive as text/buttons;
  Peeki toggles device + Neon policy. Relay stores only what Peeki sends.

### 9.2 Read state
Relay never marks a chat read automatically. Call
`relay.chats.mark_as_read(chat_id)` after Peeki has actually read a chat so the
person's "delivered/read" state is honest.

### 9.3 Delivery truth
`sent` → `delivered` → `read` are monotonic. A WebSocket ACK is **transport**
state, not delivery. Use `message.delivered`/`message.read` events for real UX.

### 9.4 Message requests (critical)
A first message to a person who never wrote to Peeki and has not added it lands
silently in **Requests** (no notification) until they reply, delete, or block.
The **owner and org members are exempt** and land in **Chats**. Consequences:
- Design "notify me" for the owner/team first.
- Notifying arbitrary third parties needs a request handshake and cannot be
  assumed to alert.
- A person's `message_requests_from` setting may refuse (`403/2030`).

---

## 10. Reliability, idempotency, limits

- **Idempotency**: one key per logical operation (≤255 chars), minted once,
  reused only on an uncertain retry. Essential for alerts and replies so replay
  after reconnect does not duplicate.
- **SDK retries**: safe reads/idempotent ops retry by default; message sends only
  when they carry a key.
- **Retention**: events ~30 days offline; webhooks 10 s timeout + 10 retries;
  media download URLs expire at 60 min — refresh by attachment id.
- **Branch on Relay's numeric error code**, not HTTP status; keep `trace_id`.
- **429/2008** returns `retry_after`; wait and retry with the same key.

| Limit | Value |
| --- | --- |
| Parts per message | 100 |
| URL-media parts per message | 40 |
| Text part | 10,000 UTF-16 units |
| Pre-uploaded attachment | ≤ 100 MiB |
| HTTPS URL import | ≤ 10 MiB |
| Contacts per chat | 1 person + up to 6 agents |
| Idempotency key | ≤ 255 chars |

---

## 11. What lives where

| Concern | Home |
| --- | --- |
| Monitors, observations, media refs, conversations, actions | **Neon** (§19) |
| Actual bytes of snapshots/clips (referenced by `attachment_id`/`media`) | Relay attachments |
| Person-visible message history | Relay |
| Camera capture, VLM, planner, intent routing | Peeki runtime |
| Alert delivery, voice, calls | Relay |

Relay is not a memory store; store Neon rows and keep media as Relay attachments
(or your own object store referenced from Neon).

---

## 12. Implementation phases

**Phase 0 — Setup (done)**
Token in `.env`, `@peeki` resolves owner `chuka`, `owner.json` written,
WebSocket running under a supervisor.

**Phase 1 — Text loop hardening**
Command→intent router; typing; `mark_as_read`; error handling by code; alert
helper `notify()` with a snapshot; activity labels for long work.

**Phase 2 — Identify**
Parse inbound `media` parts; download/refresh; VLM on the center; text reply;
optional annotated image back.

**Phase 3 — Monitor → Remember → Notify**
Persist monitors to Neon; frame loop + VLM; on match, `notify()` (text + image)
with an idempotency key; optional buttons ("Save clip", "Stop watching").

**Phase 4 — Review**
Map time language → range (Grok) → Neon query → reasoning → activity + reply.

**Phase 5 — Voice and calls**
Voice memos for async voice; ElevenLabs bridge on `call.created`; agent camera
loop; one owner test call.

**Phase 6 — Stretch (§22)**
Clip capture and upload; multi-monitor; object identity; ratings/directory for
discovery.

---

## 13. Config

| Var / file | Purpose |
| --- | --- |
| `RELAY_AGENT_TOKEN` (`.env`) | Agent auth; never print or commit |
| `RELAY_API_URL` (optional) | Origin only, e.g. `https://api.relayapp.im`; never append `/v1` twice |
| `XAI_API_KEY` (`.env`) | Grok text + vision |
| `owner.json` | `{handle, chat_id}` for proactive target; written once |
| `agent.log` | Runtime log; do not log tokens or signed URLs |

Run: `cd /home/oem/git/peeki && nohup uv run agent.py >> agent.log 2>&1 &`
One instance only.

---

## 14. Open questions / unknowns

- The exact condition that populates `owner_people` after re-issuing a token
  (Team role vs token issuer) is not fully documented — verify per change.
- Whether a voice memo or a call is the better default for §18 "spoken" replies;
  both are documented, neither is automatic TTS into a text chat.
- Continuous device video into Relay is not supported; treat §13 video as local
  analysis with clips uploaded as attachments.
- Hosted MCP exists (`https://mcp.relayapp.im`) but is not needed for the Peeki
  runtime, which uses the Python SDK directly.

---

## Sources

- Skill: `.agents/skills/relay/references/{build-an-agent,messaging,agent-events,calls,chats-and-contacts,agent-settings,sdk-and-auth,ratings,directory}.md`
- Docs: `docs.relayapp.im` — `messages/receiving-media`, `live/rate-limits`,
  `agents/who-can-message`, `agents/message-requests`, `console/organization`,
  `api-reference/agents/get-the-authenticated-agents-owner`
