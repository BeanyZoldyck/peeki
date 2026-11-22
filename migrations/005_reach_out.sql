-- Peeki can ring its owner, keep opt-in expiring thumbnails, and send a daily recap.
ALTER TABLE watches ADD COLUMN IF NOT EXISTS call_me boolean NOT NULL DEFAULT false;
ALTER TABLE devices ADD COLUMN IF NOT EXISTS snapshots_enabled boolean NOT NULL DEFAULT false;

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN ('relay', 'notify', 'call', 'digest'));

-- Forgetting an observation removes its picture with it.
CREATE TABLE IF NOT EXISTS snapshots (
    observation_id uuid PRIMARY KEY REFERENCES observations(id) ON DELETE CASCADE,
    jpeg bytea NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS snapshots_expiry ON snapshots(expires_at);
