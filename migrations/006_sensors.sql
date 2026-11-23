-- RFID cards the owner taught Peeki, and when the away tag last marked the owner out.
CREATE TABLE IF NOT EXISTS rfid_tags (
    uid text PRIMARY KEY,
    device_id text NOT NULL REFERENCES devices(id),
    action text NOT NULL CHECK (action IN ('camera', 'away')),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE devices ADD COLUMN IF NOT EXISTS away_since timestamptz;

ALTER TABLE jobs DROP CONSTRAINT IF EXISTS jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
    CHECK (kind IN ('relay', 'notify', 'call', 'digest', 'tap'));
