# Peeki — Neon Integration Plan

> **Historical proposal.** The current text-log MVP is specified in [PRD.md](PRD.md),
> implemented in `peeki/db.py` and `migrations/`, and configured through [README.md](README.md).
> Do not execute the example schema below: its partitioned observation primary key and
> Relay-event deduplication conflict target need changes. The implementation uses ordinary
> unpartitioned tables, unique job keys, and no permanent media storage for this release.

How Peeki uses Neon to satisfy the backend requirements in `PRD.md` (§4, §7, §8,
§19, §20): **persistent memory, an event/audit log, and optional blob storage**.
Neon is Peeki's **long-term brain** — the durable state that survives process
restarts and agent redeploys. Perception (camera + VLM), planning, monitor
scheduling and communication (Relay) stay in the Peeki runtime; Neon only stores
and queries structured state.

This is the memory counterpart to `relay_plan.md` (communication). It is grounded
in the PRD, the current `agent.py` runtime, and Neon docs (`neon.com/docs`).
Anything the docs do not prove is marked **unknown**.

---

## 1. Current state

| Item | State |
| --- | --- |
| Neon project | **not created yet** — no `NEON_DATABASE_URL`, no client code |
| Referenced by PRD | §4/§19 name Neon as the memory layer; §8/§9 show `query_neon` |
| Referenced by relay_plan | `query_neon(range_from_llm)` in §6.3 (placeholder) |
| Working memory today | in-process `history: dict[str, list]` in `agent.py:37` (lost on restart) |
| Dedupe today | in-process `seen: set[str]` in `agent.py:61` (lost on restart) |
| Media today | snapshots written to local disk by `esp32_view.py`; nothing uploaded |
| Concurrency | one agent process (`agent.py`), one WebSocket consumer |

The MVP loop already works in memory. Every item the PRD calls "remember",
"review", "log" or "evidence" currently has **no durable home** — that is what
this plan adds.

---

## 2. Role in the architecture

```
 Person ──text/photo/voice──▶ Relay ──message.received──▶ Peeki runtime
    ▲                                                        │
    │                                              intent router (Grok)
    │                                                        ▼
    └──reply / alert / voice ◀── Relay ◀── planner ──▶ ┌──────────────┐
                                                        │    NEON      │
                                       camera + VLM ───▶│ memory       │
                                                        │ logs         │
                                                        │ blob refs    │
                                                        └──────────────┘
                                                               │
                                                     Object Storage (bytes)
```

Neon owns three of Peeki's four layers' state (PRD §4): **Memory**, the durable
half of **Agent** (monitors, conversations, dedupe), and the record of
**Communication** (what was sent, to whom, when). It never touches **Perception**
directly.

---

## 3. Why Neon

| Capability | Why Peeki needs it |
| --- | --- |
| Serverless Postgres | One relational store for memory + logs + media metadata; SQL for time-range review queries (PRD §8) |
| `pgvector` (pre-installed) | Fuzzy/semantic recall — "Where did I last see my keys?" — without a second datastore |
| Scale-to-zero | A hackathon device is idle most of the day; compute sleeps, data persists |
| Instant branching | A copy-on-write branch per PR/test gives a disposable DB with the same schema; never test against production memory |
| Point-in-time restore | Recover from a bad migration or a runaway delete (free tier ~6 h, Launch ~7 d) |
| S3-compatible Object Storage | Snapshot/clip bytes without a separate provider; branches alongside the DB |
| SQL + HTTP drivers | Works from the Python runtime over TCP (`asyncpg`); HTTP Data API available if Peeki moves serverless |

The decisive reason is **one Postgres** for episodic memory, semantic search and
logs. Adding a vector DB or a second store for the MVP would be unnecessary
operational surface.

---

## 4. Data model overview

```text
users ──< devices ──< monitors ──< observations >── media
                 │                      │
                 │                      └──< embeddings (semantic)
                 └──< device_telemetry
users ──< conversations
users ──< notifications >── observations
relay_events (transport log + dedupe)
privacy_events (audit)
```

Mapping to the PRD's minimum model (§19):

| PRD entity | Table | Purpose |
| --- | --- | --- |
| `users` | `users` | Relay handle ↔ Peeki identity; alert target |
| `devices` | `devices` | The physical Peeki (ESP32-CAM); status, last-seen |
| `monitors` | `monitors` | Persistent NL instruction → detection prompt (PRD §6) |
| `observations` | `observations` | What Peeki believes happened (PRD §7) |
| `media` | `media` | Reference to snapshot/clip/audio bytes (PRD §7, §19) |
| `conversations` | `conversations` | Working memory per chat (replaces `history`) |
| `actions` | `actions` | Approved responses/actuators (PRD §4, §16) |
| *(new)* | `relay_events` | Transport log + idempotent dedupe (replaces `seen`) |
| *(new)* | `notifications` | Alert delivery state |
| *(new)* | `device_telemetry` | Heartbeats, fps, battery, temperature |
| *(new)* | `privacy_events` | "Forget today", "don't save video" audit (PRD §20) |

---

## 5. Memory

Peeki needs five kinds of memory. They share one database but differ in write
rate, retention and query shape.

### 5.1 Working memory — `conversations`

Replaces the in-process `history` dict (`agent.py:37`). Today a restart wipes
every chat's context; the PRD's Review and Interact modes need continuity.

- One row per turn, keyed `(chat_id, created_at)`.
- `role` is `user` / `assistant` / `system` / `tool`.
- The runtime loads the last N turns for a chat before each model call
  (`agent.py:51`), preserving the current 20-turn window (`del past[:-40]`).
- Store the raw text only. Persona lives in code, not the DB, so it can evolve
  without rewriting history.

```sql
-- last 20 turns for a chat
SELECT role, content
FROM conversations
WHERE chat_id = $1
ORDER BY created_at DESC
LIMIT 20;
```

Because Relay can replay events after a reconnect, inserts should be idempotent
on `(chat_id, event_id, direction)`.

### 5.2 Episodic memory — `observations`

The core memory (PRD §7). Every meaningful VLM result becomes a row: **Peeki
remembers descriptions of the physical world, not raw video.**

- `observed_at` is when the frame was captured, not when the row was written.
- `event_type` is the monitor's `target_event` (e.g. `person_entered_frame`) or
  `general_observation` for unfiltered periodic frames.
- `monitor_id` is nullable: a general observation may not belong to a monitor.
- `metadata jsonb` holds the model's raw JSON (confidence breakdown, boxes,
  model name/version) without schema churn.
- `description` is the human-readable sentence the Review step reasons over.

Review (PRD §8) is a straight time-range scan plus an LLM summarisation:

```sql
SELECT observed_at, event_type, description, confidence, monitor_id
FROM observations
WHERE device_id = $1
  AND observed_at >= $2 AND observed_at < $3
ORDER BY observed_at;
```

"Lightweight periodic observations" (PRD §7) are the same table with
`event_type = 'general_observation'`; they can be retained on a shorter window
(see §13).

### 5.3 Semantic memory — `embeddings`

PRD §9 asks questions a time range cannot answer: *"Did anyone touch my
backpack?"*, *"When did I last have my keys?"*. Those are entity/semantic
filters, not timestamps.

- Enable `pgvector`; embed each observation's `description` with the same model
  family used by Grok/vision text.
- Store `vector(1536)` (adjust to the embedding model's dimension) plus a
  `source` discriminator so monitors and summaries can share the table.
- HNSW index for approximate nearest-neighbour search.

```sql
CREATE EXTENSION IF NOT EXISTS vector;

SELECT o.observed_at, o.description, 1 - (e.embedding <=> $1) AS score
FROM embeddings e
JOIN observations o ON o.id = e.observation_id
WHERE e.source = 'observation'
ORDER BY e.embedding <=> $1
LIMIT 20;
```

The intended query flow mirrors PRD §9: Grok extracts
`{time constraints, semantic filters, event filters, entity filters}` →
Peeki runs a SQL filter for time/event and a vector search for semantics → the
final LLM reasons only over retrieved rows. **Embedding generation is an
external call; Neon only stores and searches the vectors.**

> **unknown:** which embedding model/dimension to standardise on is not fixed by
> the PRD. Pick one and freeze the dimension in the migration.

### 5.4 Procedural memory — `monitors`

The persistent NL instruction → detection configuration (PRD §6). This is the
difference between Peeki and a fixed CV menu.

- `natural_language_instruction` is the user's exact words (never overwrite).
- `generated_detection_prompt` is the VLM prompt Grok derived from it.
- `target_event` is the canonical event key written into `observations`.
- `notification_behavior` encodes notify-vs-silent and any recording policy.
- `enabled` supports `STOP_MONITOR` without deleting history.

Active monitors drive the frame loop: the runtime loads enabled monitors for the
device and builds a VLM prompt per monitor.

```sql
SELECT id, target_event, generated_detection_prompt, notification_behavior
FROM monitors
WHERE device_id = $1 AND enabled;
```

### 5.5 Action memory — `actions`

PRD §4/§16 allow Peeki to act after perceiving. Even before actuators exist,
record the decision trail so "why did you message me?" is answerable.

- `kind` = `notify` / `save_clip` / `stop_monitor` / future actuator.
- `status` = `planned` / `running` / `done` / `failed`.
- `observation_id` links the trigger; `payload jsonb` holds arguments.

---

## 6. Logs

Logs answer operational questions the product tables cannot: *was the event
already handled? did the alert arrive? is the device alive? did we honour a
privacy request?*

### 6.1 Transport log + dedupe — `relay_events`

Replaces the in-process `seen: set[str]` (`agent.py:61`). Relay may redeliver
events (docs + `relay_plan.md` §4), and the current `seen` set is lost on
restart, so a reconnect can double-reply or double-alert.

- Primary key on `event_id` makes the insert itself the dedupe:
  `INSERT ... ON CONFLICT (event_id) DO NOTHING` returns no row → already seen.
- Persist the **whole envelope** (`payload jsonb`) before the callback returns,
  then mark `processed_at` after the work succeeds — the ACK/processing split
  `relay_plan.md` §4 requires.
- Keep `event_type`, `direction`, `chat_id`, `trace_id` as columns for cheap
  filtering; everything else stays in `payload`.
- `status` = `received` / `processed` / `failed`; `error` for the failure text.

```sql
INSERT INTO relay_events (event_id, event_type, direction, chat_id, trace_id, payload)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (event_id) DO NOTHING
RETURNING id;   -- no row => duplicate, skip the callback
```

This is the single most valuable table for reliability: it makes the WebSocket
handler idempotent across restarts and gives a replayable audit trail.

### 6.2 Delivery log — `notifications`

`relay_plan.md` §9.3 notes that a WebSocket ACK is **transport** state, not
delivery. Proactive alerts (PRD §21 Notify) need their own record.

- `idempotency_key` unique: one logical alert, reused only on uncertain retry
  (`relay_plan.md` §10), so replays never double-notify.
- Track the monotonic `sent → delivered → read` state from Relay events.
- Store `error` and Relay's numeric `error_code` for failed sends.
- `observation_id` ties the alert back to the memory that caused it.

### 6.3 Device telemetry — `device_telemetry`

`esp32_view.py` already exposes fps, frame age, reconnects and errors over
`/status`. Sampling that into Neon gives history for "is Peeki healthy?".

- Append-only rows `(device_id, at, metrics jsonb)`.
- `metrics` mirrors the camera `status()` dict: `fps`, `frame_age_s`,
  `reconnects`, `bad_frames`, resolution.
- Also run `devices.last_seen_at` / `status` as the latest-state projection so
  liveness checks do not scan the log.

### 6.4 Privacy / audit log — `privacy_events`

PRD §20 requires explicit controls: *"Stop watching", "Forget today", "Don't
save video", "Only notify me; don't record".* When the user issues one, record
what changed, when, and what was deleted.

- `kind` = `stop_watching` / `forget_range` / `recording_policy` / `camera_off`.
- `payload jsonb` captures the affected monitor/device and the time range.
- `deleted_counts jsonb` records how many `observations`/`media` rows the action
  removed — an honest deletion audit.

### 6.5 Retention and partitioning

| Log | Retention | Mechanism |
| --- | --- | --- |
| `relay_events` | 30–90 days | native monthly partitions or `pg_partman` |
| `device_telemetry` | 7–30 days (roll up older) | partition + hourly rollup |
| `notifications` | 1 year | keep; small |
| `privacy_events` | forever | never drop audit |
| `observations` | policy-dependent (§13) | partition by month; user can forget |

Partition the two high-volume append-only logs by `created_at` so age-based
cleanup is a `DROP PARTITION`, not a mass `DELETE`.

---

## 7. Storage

PRD §7/§19 distinguish **structured memory** from **visual evidence**. Neon is
the row store; the bytes need a separate home. Three options, ranked:

| Option | Bytes live | Pros | Cons |
| --- | --- | --- | --- |
| **Neon Object Storage** (recommended) | S3-compatible bucket in the Neon project | one project/billing; branches with the DB; presigned upload/download via AWS SDK/boto3 | beta; path-style + SigV4; **unknown** long-term pricing/quotas |
| Relay attachments | Relay | already used for inbound media (`relay_plan.md` §11); no new vendor | signed URLs expire in 60 min; not a general store; couples evidence to chat |
| Small `bytea` in Postgres | same DB | simplest for thumbnails | inflates DB size/backups; not for clips |

**Decision for the MVP:** Neon Object Storage for snapshot/clip bytes, metadata
row in `media`. Relay attachments remain for media that must appear inside a
chat. Do **not** put real image/clip bytes in `observations` or as `bytea` except
for tiny (< ~64 KB) thumbnails.

`relay_plan.md` §11 already states the rule: *store Neon rows and keep media as
Relay attachments or your own object store referenced from Neon.* This plan makes
"your own object store" concrete.

`media` columns cover both providers so the choice is reversible:

- `storage_provider` = `neon_object_storage` / `relay` / `s3` / `local`
- `bucket`, `object_key` — durable identity for the bytes
- `url` — last-known signed URL (expires; refresh via `object_key`)
- `content_type`, `size_bytes`, `duration_ms`, `sha256`
- `captured_at`, `expires_at` — retention policy per artifact
- `observation_id` — the memory this evidence supports

The PRD's privacy principle **continuous perception ≠ continuous recording**
(§20) becomes a storage rule: most frames are analysed and discarded; only
`media` rows for meaningful events or explicitly requested clips are written.

---

## 8. Schema (initial migration)

```sql
-- 0. Extensions
CREATE EXTENSION IF NOT EXISTS vector;      -- pgvector, pre-installed on Neon
CREATE EXTENSION IF NOT EXISTS pgcrypto;    -- gen_random_uuid() on older PG

-- 1. Identity
CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    relay_handle  text UNIQUE NOT NULL,      -- owner.json / owner_people handle
    display_name  text,
    chat_id       text,                      -- default proactive target
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE devices (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       uuid REFERENCES users(id) ON DELETE CASCADE,
    name          text NOT NULL DEFAULT 'peeki',
    model         text,                      -- e.g. AI-Thinker ESP32-CAM
    status        text NOT NULL DEFAULT 'unknown',  -- online/offline/camera_off
    last_seen_at  timestamptz,
    metadata      jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- 2. Procedural memory
CREATE TABLE monitors (
    id                        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                   uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_id                 uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    natural_language_instruction text NOT NULL,
    generated_detection_prompt   text,
    target_event              text NOT NULL,   -- person_entered_frame, ...
    notification_behavior     jsonb NOT NULL DEFAULT '{"notify": true}'::jsonb,
    enabled                   boolean NOT NULL DEFAULT true,
    created_at                timestamptz NOT NULL DEFAULT now(),
    updated_at                timestamptz NOT NULL DEFAULT now()
);

-- 3. Episodic memory
CREATE TABLE observations (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id     uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    monitor_id    uuid REFERENCES monitors(id) ON DELETE SET NULL,
    observed_at   timestamptz NOT NULL,          -- frame capture time
    event_type    text NOT NULL,                 -- general_observation, ...
    description   text NOT NULL,
    confidence    real,
    image_reference text,                        -- media.id / object key (denormalised)
    clip_reference  text,
    metadata      jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at    timestamptz NOT NULL DEFAULT now()
) PARTITION BY RANGE (observed_at);

CREATE TABLE observations_2026_10 PARTITION OF observations
    FOR VALUES FROM ('2026-10-01') TO ('2026-11-01');

-- 4. Evidence
CREATE TABLE media (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    observation_id    uuid REFERENCES observations(id) ON DELETE CASCADE,
    device_id         uuid REFERENCES devices(id) ON DELETE CASCADE,
    kind              text NOT NULL,             -- snapshot/clip/audio/thumbnail
    storage_provider  text NOT NULL,             -- neon_object_storage/relay/s3/local
    bucket            text,
    object_key        text,
    url               text,                      -- signed, may expire
    content_type      text,
    size_bytes        bigint,
    duration_ms       integer,
    sha256            text,
    captured_at       timestamptz,
    expires_at        timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now()
);

-- 5. Working memory
CREATE TABLE conversations (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id     text NOT NULL,
    user_id     uuid REFERENCES users(id) ON DELETE SET NULL,
    event_id    text,                            -- Relay origin, for idempotency
    role        text NOT NULL,                   -- user/assistant/system/tool
    content     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (chat_id, event_id, role)
);

-- 6. Semantic memory
CREATE TABLE embeddings (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source          text NOT NULL,               -- observation/summary/monitor
    observation_id  uuid REFERENCES observations(id) ON DELETE CASCADE,
    monitor_id      uuid REFERENCES monitors(id) ON DELETE CASCADE,
    model           text NOT NULL,
    embedding       vector(1536) NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- 7. Actions
CREATE TABLE actions (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         uuid REFERENCES users(id) ON DELETE SET NULL,
    observation_id  uuid REFERENCES observations(id) ON DELETE SET NULL,
    kind            text NOT NULL,               -- notify/save_clip/stop_monitor
    status          text NOT NULL DEFAULT 'planned',
    payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    completed_at    timestamptz
);

-- 8. Logs
CREATE TABLE relay_events (
    id            bigint GENERATED ALWAYS AS IDENTITY,
    event_id      text NOT NULL,
    event_type    text NOT NULL,
    direction     text,
    chat_id       text,
    trace_id      text,
    status        text NOT NULL DEFAULT 'received',  -- received/processed/failed
    error         text,
    payload       jsonb NOT NULL,
    received_at   timestamptz NOT NULL DEFAULT now(),
    processed_at  timestamptz,
    PRIMARY KEY (id, received_at),
    UNIQUE (event_id, received_at)
) PARTITION BY RANGE (received_at);

CREATE TABLE relay_events_2026_10 PARTITION OF relay_events
    FOR VALUES FROM ('2026-10-01') TO ('2026-11-01');

CREATE TABLE notifications (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    observation_id    uuid REFERENCES observations(id) ON DELETE SET NULL,
    user_id           uuid REFERENCES users(id) ON DELETE SET NULL,
    target            text NOT NULL,             -- handle / chat_id
    idempotency_key   text UNIQUE NOT NULL,
    status            text NOT NULL DEFAULT 'sent',  -- sent/delivered/read/failed
    error_code        integer,
    error             text,
    sent_at           timestamptz NOT NULL DEFAULT now(),
    delivered_at      timestamptz,
    read_at           timestamptz
);

CREATE TABLE device_telemetry (
    id          bigint GENERATED ALWAYS AS IDENTITY,
    device_id   uuid NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    metrics     jsonb NOT NULL,
    at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id, at)
) PARTITION BY RANGE (at);

CREATE TABLE device_telemetry_2026_10 PARTITION OF device_telemetry
    FOR VALUES FROM ('2026-10-01') TO ('2026-11-01');

CREATE TABLE privacy_events (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         uuid REFERENCES users(id) ON DELETE SET NULL,
    device_id       uuid REFERENCES devices(id) ON DELETE SET NULL,
    kind            text NOT NULL,
    payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
    deleted_counts  jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT now()
);
```

Indexes (create per partition where relevant):

```sql
CREATE INDEX ON observations (device_id, observed_at DESC);
CREATE INDEX ON observations (monitor_id, observed_at DESC);
CREATE INDEX ON observations USING gin (metadata);
CREATE INDEX ON embeddings USING hnsw (embedding vector_cosine_ops);
CREATE INDEX ON media (observation_id);
CREATE INDEX ON media (expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX ON conversations (chat_id, created_at DESC);
CREATE INDEX ON relay_events (event_type, received_at DESC);
CREATE INDEX ON notifications (observation_id);
CREATE INDEX ON device_telemetry (device_id, at DESC);
```

> The `UNIQUE (event_id, received_at)` on a partitioned table is legal only
> because the partition key is included. Dedupe by `event_id` alone across
> partitions needs a separate unpartitioned `processed_events(event_id PK)`
> table — decide before enabling partitions. **unknown:** which approach fits
> the final retention window.

---

## 9. Query patterns

| User says (PRD) | Tables | Shape |
| --- | --- | --- |
| "Did you see anything yesterday?" (§8) | `observations` | time range scan |
| "When was the last time someone entered?" (§9) | `observations` | `ORDER BY observed_at DESC LIMIT 1` filtered by `event_type` |
| "Did anyone touch my backpack today?" (§9) | `embeddings` + `observations` | vector search within today's range |
| "When did I last have my keys?" (§9) | `embeddings` | vector search, no time bound |
| "Was this chair occupied between 2 and 4?" (§9) | `observations` | range + `event_type`/`metadata` |
| "Tell me when someone enters" (§5) | `monitors` | load enabled rows |
| Alert dedupe / replay safety | `relay_events` | `INSERT ... ON CONFLICT DO NOTHING` |
| Delivery truth | `notifications` | `status` timeline |

Combined filter example (Grok fills the slots):

```sql
SELECT o.observed_at, o.event_type, o.description, o.confidence
FROM observations o
WHERE o.device_id = $1
  AND o.observed_at >= $2 AND o.observed_at < $3
  AND ($4::text IS NULL OR o.event_type = $4)
ORDER BY o.observed_at;
```

---

## 10. Access and runtime

The runtime is Python 3.13 with `httpx` and `python-dotenv` (`agent.py`,
`pyproject.toml`). Add:

- **`asyncpg`** (or `psycopg[binary,pool]`) over TCP to the Neon **pooled**
  connection endpoint. Query-per-request workloads fit a small async pool.
- **`boto3`** for Neon Object Storage (S3 API, path-style addressing + SigV4).

Guidelines:

1. One async pool for the process, opened on boot (`main()` in `agent.py`).
2. Reads that feed an LLM call use a short statement timeout so a slow query
   cannot stall the WebSocket loop.
3. Writes that must be atomic (observation + media row) run in one transaction.
4. Never await the DB inside the WebSocket ACK path beyond the `relay_events`
   insert — defer reasoning to a task (`relay_plan.md` §4).
5. Log only safe fields; never log connection strings or signed URLs
   (`relay_plan.md` §13).

---

## 11. Migrations and branching

- Keep migrations as ordered SQL files (`migrations/0001_init.sql`, ...) applied
  in CI or by a small runner. Do not hand-edit the production schema.
- **Branch per change**: Neon's copy-on-write branches give a full schema+data
  copy instantly. Create a branch, run the migration, verify, then apply to
  `main` (the production branch). This is the equivalent of a disposable test DB
  with zero extra cost or setup.
- Use a separate branch (or `search_path`/database) for tests; never point tests
  at production memory.
- Point-in-time restore is the rollback path for a bad migration; still prefer a
  forward migration over restoring production when possible.
- Keep `NEON_DATABASE_URL` and object-storage keys in `.env` (already
  gitignored). The runtime reads them the same way it reads
  `RELAY_AGENT_TOKEN` / `XAI_API_KEY`.

> **unknown:** Neon's exact free-tier branch and point-in-time-restore limits as
> of this project. Verify in the Neon console before relying on long restores.

---

## 12. Security, privacy, and access control

- **RLS:** with a single trusted backend, a dedicated Postgres role with
  least-privilege grants is enough for the MVP. If a web dashboard or client ever
  talks to Neon directly, enable Row Level Security keyed on the user and use
  Neon Auth / JWT claims. **unknown:** whether Neon Auth is in scope; the PRD
  does not require a dashboard for the MVP.
- **No raw media by default:** only `media` rows for events/clips the user asked
  to keep. Frames analysed and discarded leave no bytes (PRD §20).
- **Forget/stop are data operations:** "Forget today" deletes or anonymises the
  matching `observations` (+ cascading `media`, `embeddings`) and writes a
  `privacy_events` audit row. "Stop watching" flips `monitors.enabled = false`.
  "Don't save video" sets the monitor's `notification_behavior.record = false`.
- **Evidence not in chat:** Relay stores what Peeki sends; Neon stores the canonical
  observation and a reference. A media URL expiring does not lose the memory.
- **Secrets:** never commit `NEON_DATABASE_URL`; never log it. `.env` only.

---

## 13. Retention, lifecycle, and cost

Retention is a product feature (PRD §20), not just housekeeping.

| Data | Default | User control |
| --- | --- | --- |
| `observations` (event) | 90 days | "Forget" by range/event |
| `observations` (general) | 7 days | recording policy |
| `media` snapshots | 30 days | per-monitor `record` policy |
| `media` clips | 30 days | explicit save only |
| `embeddings` | follow `observations` | cascade delete |
| `conversations` | 30 days | per-chat clear |
| `relay_events` | 30–90 days | none (ops) |
| `device_telemetry` | 30 days raw | rolled up after 7 |
| `privacy_events` | forever | immutable audit |

Cost levers: scale-to-zero for an idle device; delete partitions instead of
mass-deleting rows; keep only thumbnails in Postgres (bytes in Object Storage);
choose embedding dimensions deliberately (1536 vs 768 changes index size).

**unknown:** exact Neon storage/compute pricing and Object Storage quotas. The
free tier is documented as ~0.5 GB; size the media retention to stay under it
or move to a paid plan before the demo if clips are large.

---

## 14. Phased rollout (maps to `relay_plan.md` §12)

| Phase | Neon work |
| --- | --- |
| **0 — Setup** | Create project; write schema migration; store `NEON_DATABASE_URL`; add `asyncpg`; insert `users`/`devices` on owner resolve |
| **1 — Text loop hardening** | `conversations` (replace `history`); `relay_events` (replace `seen`); mark processed on success |
| **2 — Identify** | `observations` row per Identify; `media` row for the inbound/annotated image |
| **3 — Monitor → Remember → Notify** | `monitors` CRUD; frame loop writes `observations`; `notifications` with idempotency keys |
| **4 — Review** | time-range query + LLM summary; write the summarising turn to `conversations` |
| **5 — Voice and calls** | `conversations` for voice turns; `device_telemetry` from camera status |
| **6 — Stretch** | `embeddings` + pgvector semantic recall; `actions`; Neon Object Storage for clips; `privacy_events` |

Phase 1 is the highest-value first step: moving `history` and `seen` out of the
process makes the existing agent restart-safe with no new product surface.

---

## 15. Config

| Var / file | Purpose |
| --- | --- |
| `NEON_DATABASE_URL` (`.env`) | Pooled Postgres connection string; never print or commit |
| `NEON_OBJECT_STORAGE_*` (`.env`) | S3 endpoint, region, bucket, access key/secret (if using Object Storage) |
| `migrations/*.sql` | Ordered schema migrations |
| `owner.json` | `{handle, chat_id}`; seeds the `users` row (`agent.py:108`) |
| `agent.log` | Runtime log; no tokens, connection strings, or signed URLs |

Add `asyncpg` (and `boto3` if using Object Storage) to `pyproject.toml` when the
first DB code lands.

---

## 16. Open questions / unknowns

- **Embedding model and dimension:** not specified by the PRD; freeze before the
  first `embeddings` migration, since changing it needs a backfill and index
  rebuild.
- **Partition dedupe:** a partitioned `relay_events` cannot enforce a global
  unique `event_id`; decide between an unpartitioned dedupe table and accepting
  per-partition uniqueness.
- **Neon Object Storage maturity:** it is documented as beta; confirm quotas,
  region and pricing before storing clips for the demo.
- **Neon Auth / RLS:** only needed if a dashboard or client connects directly.
  The MVP backend is the only writer, so least-privilege grants suffice.
- **InsForge overlap:** `AGENTS.md` also configures an InsForge (Postgres) backend
  for this repo. The schema here is standard Postgres + pgvector and is portable
  between Neon and InsForge; pick one as the system of record before Phase 1 to
  avoid two memories. The PRD names Neon, so this plan assumes Neon.
- **Data API vs TCP:** if the runtime ever moves to a serverless host, Neon's
  HTTP Data API is an option; the current long-running WebSocket process is
  better served by a TCP pool.

---

## Sources

- PRD: `PRD.md` §4 (architecture), §5–§7 (monitors, observations), §8–§9
  (review, semantic queries), §15–§16 (task/command model), §19 (Neon data
  model), §20 (privacy), §21 (MVP)
- Communication plan: `relay_plan.md` §4 (events/dedupe), §9 (delivery, privacy),
  §10 (idempotency/limits), §11 (what lives where)
- Runtime: `agent.py` (`history`, `seen`, owner resolve), `esp32_view.py`
  (camera status), `pyproject.toml`, `.gitignore`
- Neon docs: `neon.com/docs/extensions/pgvector`, `neon.com/guides/vector-search`,
  `neon.com/docs/storage/overview`, `neon.com/docs/serverless/serverless-driver`,
  `neon.com/docs/guides/aws-s3`
