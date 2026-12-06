-- Private document metadata. Bucket setup is an operator decision outside this draft.
-- Review and rehearse locally after the reviewed appointment scope migration (017).
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path TO ramosolo, pg_catalog;
-- Replace the legacy permission allow-list while preserving every grant.
ALTER TABLE patient_permissions DROP CONSTRAINT patient_permissions_permission_check;
ALTER TABLE patient_permissions ADD CONSTRAINT patient_permissions_permission_check CHECK (
    permission IN ('care_plan','clinical_events','patient_concerns','diagnoses','clinical_notes',
        'psychotherapy_notes','observations','external_practitioners','export','clinical_documents','identification','medications'));
CREATE TABLE patient_documents (
	id SERIAL NOT NULL,
	institution_id INTEGER NOT NULL,
	patient_id INTEGER NOT NULL,
	uploader_id INTEGER NOT NULL,
	category VARCHAR(32) NOT NULL,
	title VARCHAR(160) NOT NULL,
	document_date DATE NOT NULL,
	series VARCHAR(32) NOT NULL,
	version INTEGER NOT NULL,
	storage_key VARCHAR(64) NOT NULL,
	mime VARCHAR(32) NOT NULL,
	byte_size INTEGER NOT NULL,
	checksum VARCHAR(64) NOT NULL,
	storage_status VARCHAR(12) NOT NULL,
	scan_status VARCHAR(12) NOT NULL,
	scan_engine VARCHAR(120),
	scanned_at TIMESTAMP WITHOUT TIME ZONE,
	review_status VARCHAR(12) NOT NULL,
	released BOOLEAN NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(patient_id, institution_id) REFERENCES patients (id, institution_id),
	UNIQUE (series, version),
	CONSTRAINT patient_document_scope_identity UNIQUE (id, patient_id, institution_id),
	CHECK (version > 0 AND byte_size BETWEEN 1 AND 2097152),
	CHECK (category IN ('medical_report','chronic_application','blank_aid_form','identity_copy','medical_aid_card','prescription','discharge_document','referral','educational_resource')),
	CHECK (mime IN ('application/pdf','image/png','image/jpeg')),
	CHECK (storage_status IN ('uploading','stored','failed')),
	CHECK (scan_status IN ('pending','clean','blocked')),
	CHECK (review_status IN ('pending','approved','rejected','superseded','revoked')),
	CHECK ((scan_status = 'pending' AND scan_engine IS NULL AND scanned_at IS NULL) OR (scan_status <> 'pending' AND scan_engine IS NOT NULL AND scanned_at IS NOT NULL)),
	CHECK (NOT released OR (storage_status = 'stored' AND scan_status = 'clean' AND review_status = 'approved')),
	FOREIGN KEY(uploader_id) REFERENCES users (id),
	UNIQUE (storage_key)
);
CREATE INDEX ix_patient_document_scope ON patient_documents (institution_id, patient_id, category, review_status);
ALTER TABLE patient_documents ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON patient_documents FROM PUBLIC;
REVOKE ALL ON SEQUENCE patient_documents_id_seq FROM PUBLIC;
DO $permissions$
DECLARE
    excluded text;
BEGIN
    FOR excluded IN SELECT rolname FROM pg_roles WHERE rolname IN
        ('anon','authenticated','service_role','authenticator','ramosolo_mail_worker')
    LOOP
        EXECUTE format('REVOKE ALL ON patient_documents FROM %I', excluded);
        EXECUTE format('REVOKE ALL ON SEQUENCE patient_documents_id_seq FROM %I', excluded);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ramosolo_app_runtime') THEN
        REVOKE ALL ON patient_documents FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT, UPDATE ON patient_documents TO ramosolo_app_runtime;
        GRANT USAGE ON SEQUENCE patient_documents_id_seq TO ramosolo_app_runtime;
        CREATE POLICY web_runtime ON patient_documents TO ramosolo_app_runtime USING (true) WITH CHECK (true);
    END IF;
END;
$permissions$;
COMMIT;
