CREATE TABLE IF NOT EXISTS devices (
    id text PRIMARY KEY,
    name text NOT NULL,
    camera_enabled boolean NOT NULL DEFAULT true,
    last_seen_at timestamptz,
    metadata jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS watches (
    id uuid PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices(id),
    instruction text NOT NULL,
    keywords jsonb NOT NULL DEFAULT '[]',
    enabled boolean NOT NULL DEFAULT true,
    active boolean NOT NULL DEFAULT false,
    last_matched_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS observations (
    id uuid PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices(id),
    frame_key text NOT NULL,
    kind text NOT NULL DEFAULT 'general',
    observed_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    previous_observed_at timestamptz,
    description text NOT NULL,
    change_description text NOT NULL DEFAULT '',
    model text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    saved boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS observations_time ON observations(device_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS observations_search ON observations USING gin
    (to_tsvector('english', description || ' ' || change_description));

CREATE TABLE IF NOT EXISTS conversations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id text NOT NULL,
    request_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(chat_id, request_id, role)
);
CREATE INDEX IF NOT EXISTS conversations_chat ON conversations(chat_id, id DESC);

-- One durable inbox/outbox. A committed job is safe to ACK to Relay.
CREATE TABLE IF NOT EXISTS jobs (
    id uuid PRIMARY KEY,
    dedupe_key text UNIQUE NOT NULL,
    kind text NOT NULL CHECK (kind IN ('relay', 'notify')),
    payload jsonb NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    attempts integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    lease_token uuid,
    error text,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_pending ON jobs(status, available_at);

CREATE TABLE IF NOT EXISTS inference_runs (
    id uuid PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices(id),
    frame_key text NOT NULL,
    observed_at timestamptz NOT NULL,
    model text NOT NULL,
    latency_ms integer NOT NULL,
    outcome text NOT NULL,
    usage jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS privacy_events (
    id uuid PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices(id),
    kind text NOT NULL,
    deleted_count integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
