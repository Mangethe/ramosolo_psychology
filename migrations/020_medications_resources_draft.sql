-- Medication version history and institution resource approvals.
-- Review and rehearse locally after the reviewed appointment scope migration (017).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path TO ramosolo, pg_catalog;
CREATE TABLE medication_records (
	id SERIAL NOT NULL,
	patient_id INTEGER NOT NULL,
	institution_id INTEGER NOT NULL,
	actor_id INTEGER NOT NULL,
	series VARCHAR(32) NOT NULL,
	version INTEGER NOT NULL,
	name VARCHAR(160) NOT NULL,
	strength VARCHAR(100),
	instructions VARCHAR(1000),
	prescriber VARCHAR(160),
	starts_on DATE,
	ends_on DATE,
	status VARCHAR(20) NOT NULL,
	source VARCHAR(24) NOT NULL,
	prescription_id INTEGER,
	reconciled_at TIMESTAMP WITHOUT TIME ZONE,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id),
	UNIQUE (series, version),
	FOREIGN KEY(prescription_id, patient_id, institution_id) REFERENCES patient_documents (id, patient_id, institution_id),
	CHECK (version > 0 AND (ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on)),
	CHECK ((source = 'patient_reported' AND status = 'reported' AND reconciled_at IS NULL) OR (source = 'clinician_confirmed' AND status IN ('active','paused','ended','entered_in_error') AND reconciled_at IS NOT NULL)),
	FOREIGN KEY(actor_id) REFERENCES users (id)
);
CREATE INDEX ix_medication_scope ON medication_records (institution_id, patient_id, series, version);
ALTER TABLE medication_records ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON medication_records FROM PUBLIC;
REVOKE ALL ON SEQUENCE medication_records_id_seq FROM PUBLIC;
CREATE TABLE resource_approvals (
	id SERIAL NOT NULL,
	institution_id INTEGER NOT NULL,
	actor_id INTEGER NOT NULL,
	resource_key VARCHAR(64) NOT NULL,
	reviewed_on DATE NOT NULL,
	approved BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (institution_id, resource_key),
	FOREIGN KEY(institution_id) REFERENCES institutions (id),
	FOREIGN KEY(actor_id) REFERENCES users (id)
);
ALTER TABLE resource_approvals ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON resource_approvals FROM PUBLIC;
REVOKE ALL ON SEQUENCE resource_approvals_id_seq FROM PUBLIC;
DO $permissions$
DECLARE
    excluded text;
BEGIN
    FOR excluded IN SELECT rolname FROM pg_roles WHERE rolname IN
        ('anon','authenticated','service_role','authenticator','ramosolo_mail_worker')
    LOOP
        EXECUTE format('REVOKE ALL ON medication_records FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON SEQUENCE medication_records_id_seq FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON resource_approvals FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON SEQUENCE resource_approvals_id_seq FROM %I', excluded);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ramosolo_app_runtime') THEN
        REVOKE ALL ON medication_records FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT ON medication_records TO ramosolo_app_runtime;
        GRANT USAGE ON SEQUENCE medication_records_id_seq TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON medication_records TO ramosolo_app_runtime USING (true) WITH CHECK (true);
        REVOKE ALL ON resource_approvals FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT, UPDATE ON resource_approvals TO ramosolo_app_runtime;
        GRANT USAGE ON SEQUENCE resource_approvals_id_seq TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON resource_approvals TO ramosolo_app_runtime USING (true) WITH CHECK (true);
    END IF;
END;
$permissions$;
COMMIT;
