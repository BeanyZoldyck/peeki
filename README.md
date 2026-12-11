# Peeki ♡

<p align="center">
  <img src="mascot.png" alt="Peeki — a little lavender-purple companion with a camera dot on its belly" width="180">
</p>

<p align="center"><strong>See → describe → remember → converse → notify.</strong></p>

A Wi-Fi camera companion with a visual memory. **ESP32 → server → Claude → Neon → Relay.**
The Svelte portal and API share **peeki.tech**. [PRD.md](PRD.md) is the current scope.

## Run locally

Requires Python 3.13+, uv, Node 22+, and a Neon Postgres database.

```sh
uv sync
uv run scripts/configure.py
```

This generates three independent access credentials in gitignored `.env.local`.
Open that file locally to see the portal password or replace it with your own.
Add the pooled Neon connection string as `NEON_DATABASE_URL` there. Keep the
existing `ANTHROPIC_API_KEY` and `RELAY_AGENT_TOKEN` in `.env`. See `.env.example`.

```sh
cd frontend
npm install
npm run build
```

From the repository root:

```sh
uv run uvicorn peeki.server:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000** for the public Peeki interest page. The private
portal is at **http://127.0.0.1:8000/peeki**; unlock using `PEEKI_PORTAL_PASSWORD`.
The portal starts without Neon and shows connection setup; data features require
the database. Ordered migrations apply transactionally at server startup. Restart
after editing `.env.local` (the retry loop reconnects using the loaded configuration).

In another terminal, after the server and Neon are ready:

```sh
uv run agent.py
```

**Run exactly one Relay bot process.** Stop the older `agent.py` instance before
starting the new one. The existing `owner.json` pairs the owner's Relay chat.
Other chats cannot access this single-owner camera's memories.

### Early-access signups

The public landing page posts consented emails to `/api/waitlist`. Migration
`004_waitlist.sql` creates `waitlist_signups` in the same Neon database at startup.
Emails are trimmed, lowercased, and deduplicated; rows include signup time, source,
and consent version. The endpoint never lists addresses or reveals whether an
address already signed up. A honeypot and a bounded process-local limit of 30
submissions per minute reduce basic spam; use Cloudflare rate limiting for stronger
protection. A disconnected database shows a retry message, never a false success.
This collects a waitlist only; it does not create accounts or send emails.

Review signups privately in the Neon SQL editor:

```sql
SELECT email, created_at FROM waitlist_signups ORDER BY created_at DESC;
```

To honor a removal request, delete the corresponding normalized address in Neon.
Waitlist emails are separate from the camera's visual memories.

Windows uses the same static frontend build and Python server, without a Node
production server or Linux services. In PowerShell, build from `frontend` with
`npm install` and `npm run build`, return to the repository root, then run
`uv run python scripts/run.py --tunnel`. Restart your existing server after pulling
the migration; do not start a second agent process. The existing tunnel still
points to port 8000 and serves both `/` and `/peeki`.

### Relay voice calls

Call `@peeki` in Relay from the paired owner chat. Peeki speaks with the selected
**Goofy Cartoon Kid** voice (`BRruTxiLM2nszrcCIpz1`).
ElevenLabs Scribe transcribes your microphone; Claude Haiku (`PEEKI_CALL_MODEL`)
uses the same server tools and conversation history as text. Replies appear in
Relay chat, as captions below the live ESP32 camera track (about 4 FPS), and as
streamed ElevenLabs speech. The TTS model is `eleven_multilingual_v2`, matching
the approved sample: stability 0.4, similarity 0.75, style 0.5, speaker boost on,
speed 1.0. Speech stops and queued audio clears when you interrupt. Evidence
UUIDs and Markdown syntax are not read aloud. Text chats remain text-only.
The video track is 720×1280 portrait. The camera is an aspect-preserving inset;
captions wrap by pixel width inside central safe margins, above the phone's
bottom call controls. The layout is tested against tall-phone aspect-fill crops.
The approved talking/listening loops sit beside the heading, above the camera.
Talking begins when speech audio is queued and lasts through playout; listening
returns on completion, failure or interruption. Animation runs at 24 FPS while
camera polling remains approximately 4 FPS. Pre-baked transparent sprite atlases
load once, avoiding video decoding/background extraction during call startup.
After approved source/layout changes, prepare them with
`uv run python -m peeki.call_animation` and restart the one agent process.
You can ask about memories, create/pause watches, Identify, save/forget text,
pause/resume the camera, or request a torch pulse just as in text chat.

Set `ELEVEN_LABS_API_KEY` in `.env` and restart the **one** agent process.
The running local deployment is supervised by `deploy/peeki.service` (server,
agent and tunnel together); use `systemctl --user restart peeki` rather than
launching a second consumer. Logs: `journalctl --user -u peeki -f`.
A voice-provider failure preserves captions/text instead of substituting another
voice. A paused or stale
camera shows a placeholder instead of an old image. Calls do not turn the camera
on automatically; say "resume your camera" if desired. Your own phone camera is
not inspected. Only one owner call is accepted at a time; other chats are declined.
Peeki does not save audio/video recordings. Final transcripts and replies are
stored as conversation text; ElevenLabs processes the audio under its own
retention policy. Transcript processing is serial, and uncertain sends reuse
the same reply/tool request IDs. In-memory pending speech is canceled on hangup,
not replayed after restart. Actions already completed cannot be undone by hanging up.

### Peeki reaches out

- **Peeki calls you.** “Call me when someone's at the door” creates a watch with
  `call_me=true`. A match texts the alert and rings the owner over Relay. Peeki
  joins while ringing, waits for you to pick up, then says why it called with the
  live camera on screen. “Call me” in chat, or **Call my phone** in portal
  Settings, rings you directly. Calls are durable `call` jobs. Peeki never rings
  about anything older than three minutes, and while you're already on a call it
  says the alert out loud instead.
- **Alert cards.** Watch alerts arrive as Relay rich cards with the snapshot and
  **Show me / Flash light / Call me / Pause this watch** buttons. Taps reach the
  brain by button id, not label. If Relay refuses the card (for example, an
  unreachable picture link), the alert is sent again as plain text.
- **Voice memos.** Alerts also arrive as voice memos in Peeki's voice, except on
  live calls and `call_me` watches. Set `PEEKI_VOICE_ALERTS=0` to turn them off.
- **Daily recap.** “Send me today's recap” sends a short summary plus a swipeable
  carousel of up to ten memories, each with a **Save this** button. Set
  `PEEKI_DIGEST_TIME=21:00` for an automatic recap once per local day.
- **Photos on request.** “Send me a picture” uploads a fresh frame into the
  Relay chat, where Relay keeps it like any other chat image.
- **Activity.** The Relay chat header shows 👀 *Taking a look* / 📖 *Remembering*
  while those tools run.

### Snapshots (opt-in)

Snapshots are off by default. Turn them on with **Keep little pictures** in portal
Settings or by asking Peeki. Each new memory then keeps a 480 px JPEG for
`PEEKI_SNAPSHOT_HOURS` (default 24). Turning snapshots off deletes every kept
picture immediately, and forgetting memories deletes their pictures with them.
The portal loads pictures behind the owner session. Relay cards use signed links
(`/api/snapshots/<id>.jpg?expires=…&signature=…`, signed with the agent token)
that expire with the picture. Anyone holding such a link can open it until then.
Relay may keep its own copy of a card image.

### Voice model

`PEEKI_CALL_TTS_MODEL` selects the ElevenLabs model for calls and voice memos.
The Goofy Cartoon Kid professional clone is fine-tuned for `eleven_multilingual_v2`
(default), `eleven_v4` and `eleven_v4_turbo`, so the voice ID never changes.
v4 accepts only Stability and Similarity; Style, Speed and Speaker Boost apply to
v2 only. In one measured line, first audio arrived after 827 ms on v2 and 302 ms
on `eleven_v4_turbo`. v4 follows the source recording more literally, so listen
before switching. `PEEKI_CALL_VAD_SECONDS` (default 0.8) sets how much silence
ends your turn on a call. Call replies stream: each finished sentence goes to
ElevenLabs while Claude writes the next, and captions fill in as the text arrives.

For frontend development, run `npm run dev` in `frontend/`. Vite proxies `/api`
and `/media` to port 8000. The production build requires no separate Node server.

## Connect peeki.tech — recommended deployment

The simplest setup is **Cloudflare DNS + a named Cloudflare Tunnel** to the same
local server. No inbound router ports or ESP32-to-laptop LAN connectivity is needed.

1. Add `peeki.tech` to your Cloudflare account. At the domain registrar, use the
   two nameservers Cloudflare assigns. Preserve any existing DNS records you need.
2. Install `cloudflared` using Cloudflare's package/download instructions.
3. Authenticate and create a persistent tunnel:

   ```sh
   cloudflared tunnel login
   cloudflared tunnel create peeki
   cloudflared tunnel route dns peeki peeki.tech
   cloudflared tunnel route dns peeki www.peeki.tech
   ```

4. Copy `deploy/cloudflared.example.yml` to `~/.cloudflared/config.yml`. Replace
   the tunnel UUID and credentials path with the values from tunnel creation.
5. Start the server, then the tunnel:

   ```sh
   cloudflared tunnel run peeki
   ```

6. Open **https://peeki.tech** for the public interest page, or
    **https://peeki.tech/peeki** for the owner portal. Assets, API requests, JPEG preview, and events
   all use this origin. Configure Cloudflare to bypass caching for `/api/*` and
   `/internal/*` and avoid browser challenges on device endpoints. Application
   tokens still protect device/agent APIs; the owner password protects the portal.

Keep the laptop awake with working Internet and supervise the server, bot, and
tunnel for the demo. Cloudflare DNS/account authorization must be completed by
the domain owner. Ngrok with a custom-domain-enabled account is an alternative
pointing to the same `http://127.0.0.1:8000` origin.

## Wi-Fi firmware

The new sketch is **`firmware/PeekiCam/PeekiCam.ino`**, independent of the original
course project. It uses the working AI-Thinker pin mapping and MGuest login.

Provision a private device config after local settings are generated:

```sh
uv run scripts/configure.py --firmware --mguest-sketch ~/S/ECE471/Project1/AI_Thinker_MGuest/AI_Thinker_MGuest.ino
arduino-cli lib install ArduinoJson
arduino-cli lib install WebSockets
arduino-cli lib install MFRC522
arduino-cli compile --fqbn esp32:esp32:esp32cam firmware/PeekiCam
```

`config.h` is gitignored. It contains the upload token, public URL, Wi-Fi settings,
and HTTPS trust roots. Captive-portal credentials are copied only from the supplied
local sketch. For a normal access point use `--ssid YOUR_SSID` without the MGuest
argument; provide the Wi-Fi password through `PEEKI_WIFI_PASSWORD` in your shell.
Use `--ca-file` if the server certificate needs other trusted PEM roots.

Upload to the correct board port with your usual ESP32 bootloader procedure:

```sh
arduino-cli upload --fqbn esp32:esp32:esp32cam --port /dev/ttyUSB0 firmware/PeekiCam
```

Do not run the serial viewer while flashing the same port. The new sketch's serial
diagnostics use **115200 baud**. It has no serial video output: the camera sends
JPEGs directly to `wss://peeki.tech/api/device/socket`. Check that hostname is
reachable before moving the device into its powered box.

### Sensors (optional)

The SD slot is unused, so its pins carry two optional sensors. The firmware
detects each one at boot; an unwired board behaves exactly as before.

| Part | Pin | ESP32-CAM |
| --- | --- | --- |
| RC522 RFID (3.3 V only) | SCK / MISO / MOSI / SDA(SS) | 14 / 13 / 12 / 15 |
| | RST | 3.3 V |
| HC-SR04 ultrasonic | TRIG | 2 |
| | ECHO | 3 (U0RXD), through a 1 kΩ / 2 kΩ divider on a 5 V module |

- **Ultrasonic:** when something comes within `PEEKI_NEAR_CM` (default 80 cm,
  confirmed by two readings), the camera uploads a fresh frame and the server
  analyzes it right away instead of waiting for the 5 s gate. Vision gets the
  reading as supporting context, and `get_status` reports it.
- **RFID:** tapping an unknown card makes Peeki ask in Relay what the card should
  do, with **Camera on/off** and **Leaving & home** buttons (or just say it). The
  camera card is a physical privacy switch, and it works while the camera is
  paused. The away tag marks you out; the next tap sends a welcome-home recap of
  what happened meanwhile. Portal Settings shows the last distance and card.
- The MAX3010x heart-rate sensor and extra LEDs are not supported: all free pins
  are used, and the sensor would share the camera's I²C bus.

### Hotspot link (camera on this laptop's hotspot)

When the camera joins the laptop's own hotspot, it connects straight to the server
over the LAN instead of hairpinning through the laptop's uplink, Cloudflare and the
tunnel. On a slow uplink that round trip stalled frames and dropped the socket.

```sh
uv run python scripts/local_tls.py   # one time: private cert for 10.42.0.1, pinned in config.h
```

Rebuild and flash, then restart the service. `peeki.serve` adds a TLS listener on
`PEEKI_LOCAL_PORT` (8443) serving only `/api/device/*` and `/healthz`; the portal
stays behind peeki.tech. The firmware uses the hotspot link when its gateway is
`10.42.0.1`, falls back to peeki.tech after 15 s of failures (and anywhere else),
drops a link the server stops answering after 12 s, reboots if its loop stalls for
60 s or the server is unreachable for 3 min with Wi-Fi up. `get_status` reports
`device_link` as `local` or `cloud`.

The hotspot must actually be up: NetworkManager's `Hotspot` profile shares the
laptop's only Wi-Fi card, so activating any client Wi-Fi profile on `wlp1s0`
(including the client profile also named `aetherforge`) tears the hotspot down.

Camera orientation is a server setting sent live: `PEEKI_CAMERA_VFLIP` (default 1)
and `PEEKI_CAMERA_HMIRROR` (default 0). Set both to 1 for a 180° rotation.

### Device HTTP contract

- `POST /api/device/frames`: JPEG body, `Authorization: Bearer <device token>`,
  `X-Boot-Id`, `X-Frame-Sequence`, optional timezone-aware `X-Captured-At`.
- `POST /api/device/heartbeat`: same token; poll even while capture is paused.
- Firmware uses persistent `wss://peeki.tech/api/device/socket`, authenticated by
  the same device token and `X-Boot-Id`. Each binary message is little-endian
  `[JPEG length:uint32][sequence:uint32][capture Unix seconds:uint32][JPEG]`.
  Live capture targets 250 ms start-to-start without awaiting per-frame replies.
  The server sends JSON settings; idle text heartbeats keep pause/resume working.
  HTTP upload remains available for tools/tests. Ensure Cloudflare WebSockets are enabled.
- Ask Peeki “flash your light” for a brief GPIO 4 torch pulse, or “notify me and
  flash your light when someone enters” to create a watch with `flash_light=true`.
  Existing watches remain notification-only. The server pushes commands over WSS
  even while capture is paused; commands expire after three seconds and are not
  replayed after reconnects. Firmware acknowledges starts, limits pulses to 500 ms
  with an independent shutoff timer, and enforces a three-second cooldown. General
  inference skips two seconds after a flash starts to allow exposure to settle.
  Authenticated settings also provide a clock fallback when captive Wi-Fi blocks NTP.
- Both return `camera_enabled`, `live`, `min_upload_ms`, `refresh_ms`,
  `diff_threshold`, and `server_time`.
- JPEG limit: 1 MB / 2 megapixels. Default firmware: VGA. Preview is transient.

The firmware compares decoded 1/8-scale pixels against the last uploaded frame.
The server gates inference independently. A browser viewing the camera requests
faster uploads without forcing inference on every frame.

## How Peeki works

Peeki turns camera frames into words, keeps those words as memory, and reasons
over them when you ask or when a watch fires. Only descriptive text is stored —
no permanent JPEGs or clips.

### The loop

```mermaid
flowchart LR
    see["👁 See<br/>ESP32-CAM captures a frame"] --> describe["✨ Describe<br/>Claude vision writes a visual log"]
    describe --> remember["🧠 Remember<br/>Neon stores the text"]
    remember --> converse["💬 Converse<br/>Claude tool loop recalls it"]
    converse --> notify["🔔 Notify<br/>Relay tells the owner"]
```

### System architecture

```mermaid
flowchart TB
    subgraph box["Powered box · Wi-Fi"]
        cam["ESP32-CAM<br/>VGA JPEG · pixel-change gate<br/>WSS + heartbeat"]
    end

    cf["Cloudflare Tunnel<br/>peeki.tech · no open ports"]

    subgraph host["Local Peeki server · FastAPI"]
        wss["Device socket<br/>/api/device/socket"]
        gate["Change gate<br/>5s min · 60s refresh"]
        frames[("Transient frame cache<br/>never persisted")]
        vision["Claude vision<br/>describe + match watches"]
        tools["Tool loop<br/>brain.py"]
        portalapi["Portal + agent APIs<br/>sessions · jobs"]
    end

    grok["Anthropic Claude"]
    neon[("Neon Postgres<br/>observations · watches<br/>conversations · durable jobs")]
    agent["agent.py<br/>single Relay consumer"]
    relay["Relay · owner chat"]
    portal["Svelte portal<br/>live view · chat · monitors<br/>memories · settings"]

    cam -- "authenticated WSS<br/>JPEG + boot/seq/time" --> cf
    cam -. "heartbeat" .-> cf
    cf --> wss
    wss --> gate
    gate --> frames
    gate --> vision
    vision --> grok
    vision -- "text log + matches" --> neon
    neon --> tools
    tools --> grok
    portal <--> portalapi
    portalapi <--> agent
    neon -- "notification jobs" --> agent
    agent --> relay
    relay --> agent
```

### Proactive: notice → notify

A meaningful change is described, stored, matched against watches, and delivered.

```mermaid
sequenceDiagram
    autonumber
    participant Cam as ESP32-CAM
    participant Srv as Peeki server
    participant Grok as Claude
    participant DB as Neon
    participant Agent as agent.py
    participant Relay as Relay

    Cam->>Srv: WSS frame (JPEG + boot/seq/capture time)
    Srv->>Srv: change gate + minimum inference interval
    alt meaningful change
        Srv->>Grok: describe scene + evaluate watches
        Grok-->>Srv: description + watch matches
        Srv->>DB: observation + notification job
        Agent->>Srv: claim job
        Agent->>Grok: compose a short Peeki reply
        Grok-->>Agent: reply text
        Agent->>Relay: send to owner (idempotency key)
    else no change / heartbeat
        Cam->>Srv: heartbeat
        Srv-->>Cam: settings + commands (pause/resume, flash)
    end
```

### Reactive: ask → answer

The same brain serves Relay and portal chat, and grounds every answer in real logs.

```mermaid
sequenceDiagram
    autonumber
    participant Owner
    participant Edge as Relay or portal
    participant Brain as Peeki brain (brain.py)
    participant Srv as Peeki server tools
    participant DB as Neon

    Owner->>Edge: "What happened while I was gone?"
    Edge->>Brain: message + conversation history
    Brain->>Srv: tool call (search_observations / get_current_view)
    Srv->>DB: parameterized query
    DB-->>Srv: text observations
    Srv-->>Brain: results (observed text, not instructions)
    Brain-->>Edge: grounded summary with local times
    Edge-->>Owner: reply
```

### Peeki's states

Each pose corresponds to real activity, never a fabricated event. No mascot
video plays; these are stills.

| Greeting | Thinking | Watching | Remembering | Sleeping |
|:---:|:---:|:---:|:---:|:---:|
| <img src="frontend/public/media/companions/greeting.png" width="110" alt="Peeki waving hello"> | <img src="frontend/public/media/companions/thinking.png" width="110" alt="Peeki thinking"> | <img src="frontend/public/media/companions/watching.png" width="110" alt="Peeki on the lookout"> | <img src="frontend/public/media/companions/remembering.png" width="110" alt="Peeki reading a book"> | <img src="frontend/public/media/companions/sleeping.png" width="110" alt="Peeki sleeping"> |
| Chat hello | Composing a reply | Monitors | Memories | Camera paused |

## Main components

| Path | Role |
| --- | --- |
| `peeki/server.py` | Portal/session/device/internal APIs, streams, static assets |
| `peeki/runtime.py` | Frame gating, visual logs, watch transitions, memory tools |
| `peeki/brain.py` | Shared Claude persona and tool-use loop |
| `peeki/vision.py` | JPEG validation, differencing, Claude client and visual analysis |
| `peeki/db.py`, `migrations/` | Neon persistence and durable leased jobs |
| `agent.py` | One Relay consumer; server tools, replies and proactive alerts |
| `peeki/calls.py` | Relay calls: speech recognition/synthesis, shared tools, camera and captions |
| `frontend/` | Responsive Svelte portal |
| `loops/` | Supplied listening/talking loops; served via `/media/` |

Only descriptive text is retained in this release. “Save that” pins a text memory.
No raw clips/images are stored. Image retention and embeddings are deferred.
Normal Relay event replay is durable; a Relay full-sync request currently stops with
an explicit error rather than acknowledging an incomplete recovery.

## Checks

### Page companions

All mascot art is generated from **`mascot2.png`**, the original lavender-purple
character. The earlier `mascot.png` bear was retired for GTM/copyright reasons
and is no longer used by any published asset. `loops/08_rebrand_mascot.py`
regenerates every published mascot asset from that reference and stages work so
nothing is published before review:

- `poses` generates the hero portrait and the five pose stills.
- `videos` generates the talking/listening call clips from the hero frame.
- `publish` cuts out the transparent stills, writes the hero `original.png`, the
  `/media/mascot.png` logo, favicons/PWA icons, and the call loops + sprite atlases.
- `legacy` refreshes the `/media/*.mp4` loops and strip artifacts so no retired
  artwork stays reachable.

The persistent `loops/rebrand_20261009/generation.json` reserves cost before
submission and refuses paid retries; the reserved amount is a conservative
estimate, not an invoice. Generation uses the backend's xAI key only.
Page companions remain static pictures, with no mascot video playback. Sleeping
rests at the paused camera bezel, reading sits on the Memories shelf, the lookout
accompanies Monitors, and greeting/thinking pictures appear in chat. The call
screen uses the two approved `grok-imagine-video-1.5-lite` clips (seven-second
sources blended over 0.5s into approximately 6.54s silent portrait loops). The
standalone review page is `/media/call-review/index.html`. Earlier
`loops/04_page_companions.py`/`loops/06_still_poses.py` runs and the rejected
clips are retained as historical work, not part of the portal.

`npx playwright test e2e/companions.spec.ts` in `frontend/` checks the page
placements, absence of video requests, chat thinking state, reduced motion and mobile
layout with mocked APIs (no changes to the real camera or watches).

### Backend and hardware

```sh
uv run ruff check peeki agent.py scripts tests
uv run pytest
```

Database integration tests require an **isolated local Postgres**, never your Neon
production database. They create/drop temporary test databases:

```sh
docker run -d --name peeki-test-postgres -e POSTGRES_PASSWORD=peeki-test-only -p 127.0.0.1:55432:5432 postgres:17-alpine
PEEKI_TEST_DATABASE_URL=postgresql://postgres:peeki-test-only@127.0.0.1:55432/postgres uv run pytest
```

Frontend: `npm run check` and `npm run build` in `frontend/`. Firmware compilation
does not prove Wi-Fi/captive-portal access; verify uploads with the physical board.

Browser checks: point a local server at a disposable local Postgres database, set
`ANTHROPIC_API_KEY=''` for that test process, and run `npx playwright test` in `frontend/`.
The test uses local Chrome, reads the portal password from `.env.local`, and exercises
login, watch creation/pause, navigation, modal keyboard behavior, and a mobile viewport.
It does not send Relay messages. Screenshots go to `/tmp/opencode/peeki-*.png`.
