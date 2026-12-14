-- Push instead of polling (audit plan 4.2). PostgreSQL delivers a NOTIFY when the transaction
-- commits, so a listener never wakes to rows it cannot see yet, and identical notifications in
-- one transaction arrive once.

-- Any new job or change of job state may make a job claimable: a new message, a retry, a
-- creator's decision, or a finished turn that unblocks the next one in its conversation.
CREATE OR REPLACE FUNCTION challenge_notify_job() RETURNS trigger AS $$
BEGIN
    PERFORM pg_notify('challenge_job', '');
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER challenge_job_notify
AFTER INSERT OR UPDATE OF state ON challenge_job
FOR EACH ROW EXECUTE FUNCTION challenge_notify_job();

-- A new event for a conversation: its open streams read it at once.
CREATE OR REPLACE FUNCTION challenge_notify_event() RETURNS trigger AS $$
BEGIN
    PERFORM pg_notify('challenge_event', NEW.conversation_id::text);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER challenge_event_notify
AFTER INSERT ON challenge_event
FOR EACH ROW EXECUTE FUNCTION challenge_notify_event();
