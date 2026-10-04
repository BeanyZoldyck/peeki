# Peeki — Implementation PRD

## 1. Product

**Peeki is a little camera bear that notices the world, remembers it in words,
and talks to its person.** An ESP32-CAM lives in a powered box and sends frames
over Wi-Fi to a server. Grok produces descriptive visual logs; Neon stores
them; a tool-using agent recalls them and responds through Relay or the portal.

**See → describe → remember → converse → notify.**

This document supersedes the earlier monitor-first MVP. The original long-term
vision is preserved in [docs/product-vision.md](docs/product-vision.md).

## 2. Confirmed decisions

- The physical device must use Wi-Fi; a laptop USB tether is not the demo transport.
- The server, not a browser, receives camera frames and runs vision inference.
- General descriptive visual logs are the memory, even without active watches.
- Users teach notification subscriptions in natural language. Matches are semantic,
  not exact string equality against a hand-coded list of event types.
- Neon is the only memory database. The inherited InsForge/Snippet configuration
  does not apply to Peeki.
- `agent.py` remains the Relay bot. It calls the server for camera access, queries,
  watch management, and durable jobs. Relay itself transports conversation/media;
  our runtime supplies Grok and the tool implementations.
- The portal has working browser chat for debugging, using the same brain and tools.
- The public hostname is **peeki.tech**. Start with a local always-on Python server
  behind a named Cloudflare Tunnel; serve the Svelte build and API on one origin.
- First release: text, visual logs, notification watches, and the portal.
- Voice/video calls follow later. The call layout will show the animated mascot
  with a small inset of the physical camera view.
- Use the supplied listening and talking loops in `loops/`.

## 3. Architecture

```text
ESP32-CAM in powered box
    │ authenticated WSS: JPEG + capture metadata / heartbeat
    ▼
peeki.tech → Cloudflare Tunnel → Peeki server (FastAPI)
    ├── Svelte portal: live view, chat, monitors, memories, device status
    ├── transient frame cache + change gate
    ├── Grok vision: description + change description + watch matches
    ├── Neon: observations, watches, conversations, inference records, jobs
    └── authenticated agent API ↔ agent.py ↔ Relay ↔ owner
```

There is no requirement for a browser to remain open. No xAI, Neon, or Relay
credentials go to the ESP32 or frontend. Device and agent API tokens are separate.
The portal uses an owner password and an HttpOnly session cookie. This MVP pairs
one device with one owner's Relay chat.

## 4. Capture and inference

### Device

Combine the working AI-Thinker camera initialization with the supplied MGuest
Wi-Fi/captive-portal logic. Capture VGA JPEGs. Decode a reduced representation
for pixel differencing; never compare compressed JPEG bytes directly.

- Compare against the last successfully uploaded frame, including cumulative changes.
- Upload on a significant difference, a periodic refresh, or active live-view demand.
- Bound upload frequency and retry with backoff. Drop obsolete frames instead of
  buffering a growing backlog.
- Send a heartbeat even when capture is paused; the response carries current settings.
- Identify and live view can temporarily request more frequent uploads.
- Include boot ID, sequence, and synchronized capture time when available.
- Use validated TLS for uploads. Captive-portal bootstrap is isolated from Peeki credentials.
- Live frames use a persistent WebSocket, avoiding tunnel buffering and per-frame HTTP
  round trips. Configuration returns asynchronously; idle heartbeats keep pause/resume working.

### Server

- Keep current and previous analyzed frames transiently in memory.
- Apply an independent server-side difference gate and minimum inference interval.
- Analyze general scene details and changes, plus current notification conditions,
  in one Grok vision request. Do not spend an extra model call just matching keywords.
- Include ordered prior/current evidence, timestamps, and elapsed time. Reset the
  baseline after a long gap. Do not invent activity between sampled frames.
- Start with a 5-second minimum inference interval, 60-second inference refresh,
  and normalized image-difference threshold of 0.035. These are configurable tuning
  defaults, not proven latency or accuracy guarantees.
- Device refresh defaults to 15 seconds; active preview targets ~4 FPS
  before network and TLS overhead. Hardware measurements determine actual throughput.
- Show errors and frame age; do not disguise a stale image as a live camera.

## 5. Visual memory

Each successful inference stores:

```text
id                       unique identity, independent of time
device_id
frame_key                boot ID + sequence
kind                     general / identify
observed_at              primary timeline timestamp, timezone-aware
received_at              server receipt time
previous_observed_at
description
change_description
model
metadata                 elapsed seconds, clock source, prompt version
saved                    pinned text memory
```

Index `(device_id, observed_at DESC)` and full-text descriptions. Timestamps are
UTC in Postgres; the agent interprets relative dates in the configured owner timezone
(default America/Detroit). If device time is unavailable or implausible, use server
receipt time and label the clock source. Keep normal unique IDs; do not use timestamps
alone as primary keys. Start with unpartitioned tables.

Separate inference records contain capture time, model, latency, outcome, and available
usage metrics. They do not duplicate visual descriptions or raw image bytes.

**First-release retention:** store text logs until explicitly forgotten; no permanent
JPEGs or video clips. `Save that` pins a text observation. Media/object-storage retention
can be added later; it is not required for this text-log MVP.

## 6. Agent tools and conversation

Grok drives a bounded tool loop. The same brain serves Relay and portal chat.

| Tool | Behavior |
| --- | --- |
| `search_observations` | Query descriptions, time range, and older-page cursor |
| `get_current_view` | Inspect a fresh frame using a specific question |
| `create_watch` | Persist natural-language notification condition and search terms |
| `list_watches` / `set_watch` | Find, enable, or pause watches |
| `save_observation` | Pin a retrieved text memory |
| `forget_observations` | Forget a time interval and clear related local context |
| `set_camera` | Pause or resume capture/general logging |
| `get_status` | Check device freshness and service state |

The model supplies arguments; the server validates them and executes parameterized
queries. Arbitrary SQL execution and per-command hard-coded memory handlers are not
needed. Persist conversation history and action results so follow-up references work.

### Review

“What happened yesterday?” → time-bounded query → evidence-grounded summary with
local times and links to actual observations. Search supports text terms and synonyms;
embeddings are deferred. Results are bounded and pageable. No matching log does not
prove no activity. Mention uncertainty and unobserved periods when relevant.

### Identify

“What MCU is this?” → inspect the fresh centered object with that exact question.
Existing descriptions may answer simple follow-ups, but a vague shape cannot establish
board identity or specifications. Request a detailed fresh analysis, read markings when
visible, and qualify uncertainty. Never infer “Arduino Nano” solely from “rectangular PCB.”

### Watches and notifications

“Tell me when someone appears in frame” stores a natural-language subscription.
Grok matches each new visual log semantically. Keyword phrases help express intent;
literal phrase equality is not the final detection rule.

For each watch return current condition (true/false/unknown), whether its requested event
occurred, and a reason. Persist active/cleared state to avoid repeatedly notifying about
the same continuing condition. Entry requires temporal evidence; existing presence does
not establish entry. A clear condition rearms a watch. Unknown must not count as clear.

Commit the observation and notification job together. `agent.py` claims jobs, composes
a brief Peeki response, and sends it to the paired Relay chat with a stable idempotency
key. Retry failures with a lease and bounded backoff. Distinguish queued/sent/failed.
“Sent” means accepted by Relay, not proof that a person read the message.

Duration-based conditions, exact counts, exercise/form analysis, and physical actions
are future extensions, not dependable first-release capabilities.

## 7. Portal

Use Svelte + TypeScript, built as static assets and served by the same Python server.
The Figma PDF export defines the visual direction: warm ivory, blush, sage, lavender,
rounded cards, generous space, understated controls, and mascot-led personality.

- **Today:** animated hero, capability cards, real live view, debug chat, recent memories.
- **Live view:** camera stream, freshness, reticle, capture pause/resume, reconnect control.
- **Monitors:** natural-language watch creation, pause/resume, notification status.
- **Memories:** description/time search, timeline, observation details, text-memory pinning.
- **Messages:** persistent portal conversation using the same tools as the Relay bot.
- **Settings:** honest connection/setup state for Neon, Grok, Relay, and the device.

Use `peeki_listening_loop.mp4` for idle/attentive states. Use subtle thought dots or memory
accents for actual processing. The talking loop is available for later speech playback;
do not present text generation as live speech. Respect reduced-motion preferences.
Responsive layout must work on phones. Empty states must not display fabricated camera
events, invented connections, or fake conversation history.

## 8. Controls and recovery

- “Stop watching” without a named watch pauses capture/general logging.
- “Stop watching the door” pauses the selected watch; general logs continue.
- “Forget today” deletes matching observations/inference records and clears local
  conversational/notification context that could repeat forgotten facts. Messages already
  sent to Relay are a separate copy and are not automatically deleted.
- Discard in-flight inference when capture/privacy state changes. Cancel unsent alerts
  for a stopped watch or paused camera.
- Persist Relay events before acknowledging delivery. Process work outside the ACK path.
- One consuming Relay connection. Portal chat does not create another connection.
- Restore pending/expired-lease jobs after restart. Expose failed jobs for debugging.
- Full-sync recovery beyond normal event replay needs canonical Relay chat rebuilding;
  do not silently acknowledge a full sync without implementing that recovery.

## 9. Acceptance

1. Powered Wi-Fi device uploads through `https://peeki.tech` with no browser open.
2. Meaningful scene changes produce descriptive Neon logs with correct capture timing.
3. A text question can retrieve memories by description/time and explain the results.
4. A watch causes one notification for a new event and does not spam on stationary presence.
5. Restart/replay preserves queued work and does not duplicate logical messages.
6. Identify requests fresh, question-specific visual detail instead of guessing from vague logs.
7. Portal controls work and mascot states correspond to real activity.
8. Camera pause and forget operations have the stated effects on in-flight and durable data.
9. The portal runs on `peeki.tech`; missing setup and offline states remain visible.

## 10. Next release

Relay voice/video calls, speech provider integration, mascot with physical-view inset,
additional expressive loops, retained snapshots, semantic embeddings, duration-based
watches, and richer video analysis. See the archived product vision for longer-term ideas.
