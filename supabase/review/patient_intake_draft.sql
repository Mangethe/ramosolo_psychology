-- Review candidate for the private schema after migration 017.
BEGIN;
SET LOCAL lock_timeout = '5s';
DO $preflight$
BEGIN
    IF to_regclass('ramosolo.appointments') IS NULL OR to_regclass('ramosolo.institutions') IS NULL
       OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('ramosolo.patients')
                      AND contype = 'u' AND convalidated AND pg_get_constraintdef(oid) = 'UNIQUE (id, institution_id)')
       OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('ramosolo.booking_requests')
                      AND contype = 'u' AND convalidated AND pg_get_constraintdef(oid) = 'UNIQUE (id, institution_id)')
       OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = to_regclass('ramosolo.memberships')
                      AND contype = 'u' AND convalidated AND pg_get_constraintdef(oid) = 'UNIQUE (user_id, institution_id)')
       OR to_regclass('ramosolo.intake_cases') IS NOT NULL OR to_regclass('ramosolo.intake_submissions') IS NOT NULL THEN
        RAISE EXCEPTION 'Intake prerequisite or empty-target check failed';
    END IF;
END;
$preflight$;

CREATE TABLE ramosolo.intake_cases (
    request_id integer PRIMARY KEY,
    institution_id integer NOT NULL,
    owner_id integer,
    due_at timestamp without time zone,
    patient_id integer,
    appointment_id integer REFERENCES ramosolo.appointments (id),
    status varchar(24) NOT NULL CHECK (status IN ('enquiry','pending_information','ready','assigned','first_booked','closed')),
    version integer NOT NULL CHECK (version > 0),
    CHECK (status IN ('enquiry','closed') OR (owner_id IS NOT NULL AND due_at IS NOT NULL)),
    CHECK (status NOT IN ('assigned','first_booked') OR patient_id IS NOT NULL),
    CHECK (status <> 'first_booked' OR appointment_id IS NOT NULL),
    CHECK (appointment_id IS NULL OR patient_id IS NOT NULL),
    FOREIGN KEY (request_id, institution_id) REFERENCES ramosolo.booking_requests (id, institution_id),
    FOREIGN KEY (patient_id, institution_id) REFERENCES ramosolo.patients (id, institution_id),
    FOREIGN KEY (owner_id, institution_id) REFERENCES ramosolo.memberships (user_id, institution_id)
);
CREATE INDEX intake_cases_scope ON ramosolo.intake_cases (institution_id, owner_id, status, due_at);
CREATE TABLE ramosolo.intake_submissions (
    institution_id integer REFERENCES ramosolo.institutions (id),
    key varchar(64),
    fingerprint varchar(64) NOT NULL,
    PRIMARY KEY (institution_id, key)
);
ALTER TABLE ramosolo.intake_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE ramosolo.intake_submissions ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ramosolo.intake_cases, ramosolo.intake_submissions FROM PUBLIC;
DO $permissions$
DECLARE
    role_name name;
BEGIN
    FOR role_name IN SELECT rolname FROM pg_roles WHERE rolname IN
        ('anon','authenticated','service_role','authenticator','ramosolo_mail_worker')
    LOOP
        EXECUTE format('REVOKE ALL ON ramosolo.intake_cases, ramosolo.intake_submissions FROM %I', role_name);
    END LOOP;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ramosolo_app_runtime') THEN
        REVOKE ALL ON ramosolo.intake_cases, ramosolo.intake_submissions FROM ramosolo_app_runtime;
        GRANT SELECT, INSERT, UPDATE ON ramosolo.intake_cases TO ramosolo_app_runtime;
        GRANT SELECT, INSERT ON ramosolo.intake_submissions TO ramosolo_app_runtime;
        CREATE POLICY intake_web_cases ON ramosolo.intake_cases
            TO ramosolo_app_runtime USING (true) WITH CHECK (true);
        CREATE POLICY intake_web_submissions ON ramosolo.intake_submissions
            TO ramosolo_app_runtime USING (true) WITH CHECK (true);
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname IN
            ('anon','authenticated','service_role','authenticator','ramosolo_mail_worker')
        AND (has_table_privilege(rolname, 'ramosolo.intake_cases', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
          OR has_table_privilege(rolname, 'ramosolo.intake_submissions', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'))) THEN
        RAISE EXCEPTION 'An excluded role can access intake tables';
    END IF;
    IF (SELECT count(*) FROM pg_class WHERE oid IN ('ramosolo.intake_cases'::regclass,
            'ramosolo.intake_submissions'::regclass) AND relrowsecurity) <> 2
        OR EXISTS (SELECT FROM ramosolo.intake_cases) OR EXISTS (SELECT FROM ramosolo.intake_submissions) THEN
        RAISE EXCEPTION 'Intake postcondition check failed';
    END IF;
END;
$permissions$;
COMMIT;
