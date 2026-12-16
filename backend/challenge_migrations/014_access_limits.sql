CREATE TABLE challenge_access_limit (
    scope text PRIMARY KEY,
    window_start timestamptz NOT NULL,
    requests int NOT NULL CHECK (requests > 0)
);

CREATE INDEX challenge_access_limit_window ON challenge_access_limit(window_start);
