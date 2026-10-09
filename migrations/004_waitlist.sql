CREATE TABLE waitlist_signups (
    email text PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    source text NOT NULL DEFAULT 'landing',
    consent_version text NOT NULL DEFAULT 'early-access-v1'
);
