-- When each chat message was written, so the conversation can show times and day breaks.
-- Messages written before this migration keep no time and the interface shows none for them.
ALTER TABLE challenge_message ADD COLUMN IF NOT EXISTS created_at timestamptz;
ALTER TABLE challenge_message ALTER COLUMN created_at SET DEFAULT now();
