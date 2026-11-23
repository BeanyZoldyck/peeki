All three are from the same session: `ses_efba6857bffedDVEgs4PJAxgOS` — "Aligning Peeki PRD, ESP32-CAM pipelines, and frontend design" (`/home/oem/git/peeki`), 2026-10-04. Chronologically:

---

## Error 1 — Muted before joining the room (`CallRoomError`)
**When:** 09:14–09:15 · seq 3978 → 4011 · `peeki/calls.py` (`SilentCall`)

**What you saw:** you pasted the log at seq 3978:
> `peeki.calls Silent call closed: 01a1070d-...` / `peeki.agent Call failed (CallRoomError ...`

**How it occurred:** the silent-call startup called `transport.set_muted(True)` *before* `await transport.connect()`. Relay treats mute as a **room-state message**, so it can only be sent once the agent has actually joined the room. Sending it first made Relay reject the whole join with `CallRoomError`, and the call closed.

**Fix (seq 4011–4029):** moved `set_muted(True)` to *after* `connect()` ("Mute is a room-state message, so it requires a joined room"), plus a regression test asserting the startup order `publish → stt-open → connect → mute → stt-close → close`.

---

## Error 2 — Camera command invalidated its own reply (no voice, call dropped after ~20s)
**When:** 09:50–09:51 · seq 4278 → 4318 → 4397/4455 · `peeki/runtime.py`

**What you saw (seq 4278):**
> "i just called, and didn't here any voice, and the call dropped after 20 seconds"

**How it occurred:** the logs (seq 4300) showed the call connected at 09:50:45 and the greeting loaded fine, then `POST /internal/turn` returned **503 three times** (09:50:53, 09:51:01, 09:51:05), followed by "Voice call closed" and "Call failed (RuntimeError)".

Chain of events:
1. You asked Peeki to turn on his camera.
2. The `set_camera` tool bumped `memory_epoch`/`privacy_epoch` in the DB.
3. The reply that was already being composed still carried the **pre-bump epoch**, so when it tried to store the turn the memory-version check rejected it — "the reply failed before reaching TTS."
4. The turn retried 3×, all rejected, so nothing was ever spoken (no voice), and the error handler closed the call.

**Fix (seq 4397):** capture the epoch returned by the `UPDATE … RETURNING memory_epoch` as `camera_epoch` and return *that* from `set_camera`, so the reply's own tool action no longer invalidates its version check. Also made a failed conversational turn recover instead of dropping the call. (seq 4455: "the camera command succeeded, but saving its reply failed—preventing speech and eventually closing the call.")

---

## Error 3 — Blank/invalid Opus audio packet killed the audio decoder
**When:** 11:47 · seq 5065/5078 → 5135 → 5159/5227 · `peeki/call_audio.py` (new)

**What you saw (seq 5065, 5078):**
> "I just asked lil bro to turn on his cam and the call crashed. can you diagnose in logs?"

**How it occurred:** the logs showed an **incoming audio decoder crash**, not a camera problem (seq 5135):
- 11:47:05 — Relay's Opus decoder threw `av.error.EOFError`, killing its audio worker thread.
- 11:47:20 — the call closed with `RuntimeError`.
- The camera was simply `404`; no camera tool request was involved.

Root cause reproduced locally: an **empty Opus audio packet flushes the PyAV decoder**, so the *next* normal packet raises EOF, and that exception propagated up and terminated the audio thread and the call. (Same family as "blank or invalid" audio coming through the ElevenLabs/Relay audio path.)

**Fix (seq 5159–5227):** new `peeki/call_audio.py` with `install_opus_guard()` wrapping `OpusDecoder.decode`:
- empty packet → return `[]` (treat as silence, not end-of-stream),
- `EOFError` → reset the decoder and retry, then discard if it still fails,
- `InvalidDataError` → discard the one malformed packet.

Tests added, 33 passed, deployed.

---

**Quick reference**

| # | Time | Trigger | Result | Fix location |
|---|------|---------|--------|--------------|
| 1 | 09:15 | `set_muted()` before `connect()` | `CallRoomError`, silent call closed | `peeki/calls.py` (move mute after join) |
| 2 | 09:51 | `set_camera` bumped `memory_epoch` mid-reply | turn rejected (503×3), no voice, call dropped | `peeki/runtime.py` (return camera epoch; survive failed turn) |
| 3 | 11:47 | empty Opus packet flushed decoder | `av.error.EOFError` → `RuntimeError`, call crashed | `peeki/call_audio.py` (Opus guard) |
