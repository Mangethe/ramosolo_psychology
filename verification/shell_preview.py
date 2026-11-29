"""Disposable loopback preview. Synthetic records, in-memory DB, no delivery."""
import os
import sys
from pathlib import Path
os.environ.update(PYTHON_DOTENV_DISABLED='1',APP_ENV='test',DATABASE_URL='sqlite://',
    FLASK_SECRET_KEY='synthetic-shell-preview-only')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from datetime import timedelta
import json
from werkzeug.serving import make_server,WSGIRequestHandler
from werkzeug.security import generate_password_hash
from app import create_app
from booking_terms import booking_terms
from extensions import db
from models import (AccountVerification, User, Institution, Membership, Patient, CareAssignment,
                    Appointment, ClinicalRecord, ClinicalWorkflow, BookingRequest, IntakeCase)
from medical_services import utcnow


class QuietHandler(WSGIRequestHandler):
    def log_request(self,*args,**kwargs):pass


app=create_app({'TESTING':True,'SQLALCHEMY_DATABASE_URI':'sqlite://',
    'SQLALCHEMY_ENGINE_OPTIONS':{},'SECRET_KEY':'synthetic-shell-preview-only',
    'AUTH_REQUIRE_STAFF_MFA':False,'AUTH_SSO_ENABLED':False,
    'PRIVATE_CANARY':'SYNTHETIC_BROWSER_SECRET_8a73'})
with app.app_context():
    db.create_all()
    institution=Institution(name='Synthetic preview practice',kind='medical')
    db.session.add(institution);db.session.flush();users={}
    app.config['PUBLIC_INSTITUTION_ID'] = institution.id
    app.config['PATIENT_INTAKE_ENABLED'] = True
    app.config['CLINICAL_INTEGRITY_ENABLED'] = True
    app.config['OWNED_FOLLOWUP_ENABLED'] = True
    app.config['BOOKING_TERMS'] = booking_terms(json.dumps({
        'Individual therapy': {'currency': 'ZAR', 'fee': '123.00', 'deposit': '0.00',
            'cancellation': 'Synthetic cancellation terms', 'no_show': 'Synthetic missed-appointment terms',
            'refund': 'Synthetic refund terms'}
    }), institution.id)
    preview_password_hash = generate_password_hash('Synthetic-preview-123!')
    for role in ('dr','dr_assist','nurse','admin','patient'):
        user=User(name='Preview '+role, email=role+'@example.test', password_hash=preview_password_hash)
        db.session.add(user);db.session.flush();users[role]=user
        db.session.add(AccountVerification(user_id=user.id,verified_email=user.email,verified_at=1))
        db.session.add(Membership(institution_id=institution.id,user_id=user.id,role=role,
            supervising_doctor_id=users['dr'].id if role=='dr_assist' else None))
    p=Patient(institution_id=institution.id,doctor_id=users['dr'].id,
        user_id=users['patient'].id,name='Synthetic preview patient')
    db.session.add(p);db.session.flush()
    db.session.add(CareAssignment(patient_id=p.id,nurse_id=users['nurse'].id))
    db.session.add(Appointment(patient_id=p.id,doctor_id=p.doctor_id,starts_at=utcnow()+timedelta(days=3),
        service='General consultation',status='scheduled'))
    enquiry = BookingRequest(institution_id=institution.id, name='Synthetic intake enquirer',
        email='intake-preview@example.test', phone='0200000000', service='General consultation',
        preferred_at=utcnow()+timedelta(days=3), consent_at=utcnow())
    db.session.add(enquiry)
    db.session.flush()
    db.session.add(IntakeCase(request_id=enquiry.id, institution_id=institution.id,
        owner_id=users['dr_assist'].id, due_at=enquiry.preferred_at, status='ready'))
    db.session.add(ClinicalWorkflow(institution_id=institution.id, patient_id=p.id,
        author_id=users['dr'].id, kind='clinical_notes', encounter_at=utcnow()-timedelta(days=1),
        content='Synthetic unsigned draft'))
    foreign=Institution(name='Synthetic other institution',kind='medical')
    db.session.add(foreign);db.session.flush()
    foreign_patient=Patient(institution_id=foreign.id,doctor_id=users['dr'].id,
        name='SYNTHETIC_BROWSER_FOREIGN_PATIENT_2b19')
    db.session.add(foreign_patient);db.session.flush()
    db.session.add(ClinicalRecord(institution_id=foreign.id,patient_id=foreign_patient.id,
        author_id=users['dr'].id,kind='diagnoses',content='SYNTHETIC_BROWSER_CLINICAL_743a'))
    db.session.commit()

if __name__=='__main__':
    server=make_server('127.0.0.1',0,app,request_handler=QuietHandler)
    print(json.dumps({'port':server.server_port}),flush=True)
    server.serve_forever()
