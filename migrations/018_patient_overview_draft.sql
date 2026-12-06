-- Patient overview. Legacy display names and records remain authoritative.
-- Review and rehearse locally after the reviewed appointment scope migration (017).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path TO ramosolo, pg_catalog;
CREATE TABLE patient_overviews (
	patient_id INTEGER NOT NULL,
	institution_id INTEGER NOT NULL,
	first_names VARCHAR(120),
	surname VARCHAR(120),
	preferred_name VARCHAR(120),
	aid_scheme VARCHAR(120),
	aid_plan VARCHAR(120),
	aid_membership VARCHAR(80),
	identification_value VARCHAR(40),
	PRIMARY KEY (patient_id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id)
);
ALTER TABLE patient_overviews ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON patient_overviews FROM PUBLIC;
CREATE TABLE diagnosis_reviews (
	id SERIAL NOT NULL,
	patient_id INTEGER NOT NULL,
	institution_id INTEGER NOT NULL,
	record_id INTEGER NOT NULL,
	actor_id INTEGER NOT NULL,
	status VARCHAR(20) NOT NULL,
	release_text VARCHAR(240),
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id),
	CHECK (status IN ('active','resolved','entered_in_error')),
	FOREIGN KEY(record_id) REFERENCES clinical_records (id),
	FOREIGN KEY(actor_id) REFERENCES users (id)
);
CREATE INDEX ix_diagnosis_review_scope ON diagnosis_reviews (institution_id, patient_id, record_id, id);
ALTER TABLE diagnosis_reviews ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON diagnosis_reviews FROM PUBLIC;
REVOKE ALL ON SEQUENCE diagnosis_reviews_id_seq FROM PUBLIC;
CREATE TABLE practitioner_disciplines (
	practitioner_id INTEGER NOT NULL,
	patient_id INTEGER NOT NULL,
	institution_id INTEGER NOT NULL,
	discipline VARCHAR(32) NOT NULL,
	PRIMARY KEY (practitioner_id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id),
	FOREIGN KEY(practitioner_id) REFERENCES external_practitioners (id)
);
ALTER TABLE practitioner_disciplines ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON practitioner_disciplines FROM PUBLIC;
CREATE TABLE appointment_classifications (
	appointment_id INTEGER NOT NULL,
	patient_id INTEGER NOT NULL,
	institution_id INTEGER NOT NULL,
	discipline VARCHAR(32) NOT NULL,
	visit_format VARCHAR(12) NOT NULL,
	PRIMARY KEY (appointment_id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id),
	FOREIGN KEY(appointment_id) REFERENCES appointments (id)
);
ALTER TABLE appointment_classifications ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON appointment_classifications FROM PUBLIC;
CREATE TABLE external_visits (
	id SERIAL NOT NULL,
	patient_id INTEGER NOT NULL,
	institution_id INTEGER NOT NULL,
	practitioner_id INTEGER NOT NULL,
	actor_id INTEGER NOT NULL,
	starts_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	visit_format VARCHAR(12) NOT NULL,
	status VARCHAR(12) NOT NULL,
	source VARCHAR(24) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id),
	CHECK (status IN ('reported','scheduled','completed','cancelled','no_show')),
	CHECK ((source = 'patient_reported' AND status = 'reported') OR (source = 'practice_confirmed' AND status <> 'reported')),
	FOREIGN KEY(practitioner_id) REFERENCES external_practitioners (id),
	FOREIGN KEY(actor_id) REFERENCES users (id)
);
CREATE INDEX ix_external_visit_scope ON external_visits (institution_id, patient_id, starts_at);
ALTER TABLE external_visits ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON external_visits FROM PUBLIC;
REVOKE ALL ON SEQUENCE external_visits_id_seq FROM PUBLIC;
DO $permissions$
DECLARE
    excluded text;
BEGIN
    FOR excluded IN SELECT rolname FROM pg_roles WHERE rolname IN
        ('anon','authenticated','service_role','authenticator','ramosolo_mail_worker')
    LOOP
        EXECUTE format('REVOKE ALL ON patient_overviews FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON diagnosis_reviews FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON SEQUENCE diagnosis_reviews_id_seq FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON practitioner_disciplines FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON appointment_classifications FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON external_visits FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON SEQUENCE external_visits_id_seq FROM %I', excluded);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ramosolo_app_runtime') THEN
        REVOKE ALL ON patient_overviews FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT, UPDATE ON patient_overviews TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON patient_overviews TO ramosolo_app_runtime USING (true) WITH CHECK (true);
        REVOKE ALL ON diagnosis_reviews FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT ON diagnosis_reviews TO ramosolo_app_runtime;
        GRANT USAGE ON SEQUENCE diagnosis_reviews_id_seq TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON diagnosis_reviews TO ramosolo_app_runtime USING (true) WITH CHECK (true);
        REVOKE ALL ON practitioner_disciplines FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT ON practitioner_disciplines TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON practitioner_disciplines TO ramosolo_app_runtime USING (true) WITH CHECK (true);
        REVOKE ALL ON appointment_classifications FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT, UPDATE ON appointment_classifications TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON appointment_classifications TO ramosolo_app_runtime USING (true) WITH CHECK (true);
        REVOKE ALL ON external_visits FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT, UPDATE ON external_visits TO ramosolo_app_runtime;
        GRANT USAGE ON SEQUENCE external_visits_id_seq TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON external_visits TO ramosolo_app_runtime USING (true) WITH CHECK (true);
    END IF;
END;
$permissions$;
COMMIT;
