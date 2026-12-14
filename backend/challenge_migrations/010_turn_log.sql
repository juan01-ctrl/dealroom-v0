-- One row per worker pass over a brand turn: what the turn read, decided and wrote, and why.
-- For diagnosis and evaluation only: the negotiation never reads it, and it holds internal
-- values (price stage, model readings), so no brand-facing route returns it.
CREATE TABLE IF NOT EXISTS challenge_turn_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES challenge_job(id) ON DELETE CASCADE,
    conversation_id uuid NOT NULL REFERENCES challenge_conversation(id) ON DELETE CASCADE,
    attempt integer NOT NULL,
    result text NOT NULL,
    record jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS challenge_turn_log_by_chat
ON challenge_turn_log (conversation_id, id);
