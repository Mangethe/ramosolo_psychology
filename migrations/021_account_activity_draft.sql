-- Draft only. Review and rehearse before any hosted application.
-- Idempotency is limited to new account activity events; legacy audit rows stay unchanged.
BEGIN;

ALTER TABLE ramosolo.audit_events
    ADD COLUMN IF NOT EXISTS event_key varchar(64);

CREATE UNIQUE INDEX IF NOT EXISTS uq_audit_events_event_key
    ON ramosolo.audit_events (event_key)
    WHERE event_key IS NOT NULL;

COMMIT;
