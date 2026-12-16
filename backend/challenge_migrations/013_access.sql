CREATE TABLE challenge_principal (
    id uuid PRIMARY KEY,
    issuer text NOT NULL,
    subject text NOT NULL,
    role text NOT NULL CHECK (role IN ('brand', 'creator')),
    creator_id text REFERENCES challenge_creator(id),
    UNIQUE (issuer, subject),
    CHECK ((role = 'creator') = (creator_id IS NOT NULL))
);

CREATE TABLE challenge_session (
    token_hash text PRIMARY KEY,
    principal_id uuid NOT NULL REFERENCES challenge_principal(id) ON DELETE CASCADE,
    csrf_hash text NOT NULL,
    expires_at timestamptz NOT NULL
);

ALTER TABLE challenge_conversation ADD COLUMN brand_principal_id uuid REFERENCES challenge_principal(id);
CREATE INDEX challenge_conversation_brand_owner
ON challenge_conversation(brand_principal_id);
