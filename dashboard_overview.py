from sqlalchemy import func, select, text
from flask import current_app, g, request
from access import audit_views, patient_scope
from document_services import documents_query, downloadable_conditions
from extensions import db
from models import BookingRequest, Patient
from models.models_documents import CATEGORIES, COMPLETENESS_CATEGORIES, PatientDocument
from models.models_overview import PatientOverview


def completeness(patient_ids):
    scope = (PatientDocument.institution_id == g.membership.institution_id,
             PatientDocument.patient_id.in_(patient_ids), PatientDocument.category.in_(COMPLETENESS_CATEGORIES),
             *downloadable_conditions())
    return dict(db.session.execute(select(PatientDocument.category, func.count(PatientDocument.patient_id.distinct()))
                                    .where(*scope).group_by(PatientDocument.category)).all())


def financial_totals(institution_id):
    if not current_app.config['MEDICAL_FINANCIAL_SUMMARY_ENABLED'] or db.engine.dialect.name != 'postgresql':
        return None
    available = db.session.scalar(text("""
        SELECT coalesce(has_table_privilege(to_regclass('medical_invoices'), 'SELECT'), false)
           AND coalesce(has_table_privilege(to_regclass('medical_payment_entries'), 'SELECT'), false)
    """))
    if not available:
        return None
    return db.session.execute(text("""
        WITH billed AS (
            SELECT currency, count(*) AS invoice_count, sum(total) AS invoice_total
            FROM medical_invoices WHERE institution_id = :institution AND state <> 'void' GROUP BY currency
        ), paid AS (
            SELECT i.currency, sum(CASE WHEN p.kind = 'receipt' THEN p.amount ELSE -p.amount END) AS net_paid
            FROM medical_payment_entries AS p JOIN medical_invoices AS i
              ON i.id = p.invoice_id AND i.institution_id = p.institution_id
            WHERE p.institution_id = :institution GROUP BY i.currency
        )
        SELECT coalesce(billed.currency, paid.currency) AS currency, coalesce(invoice_count, 0) AS invoice_count,
               coalesce(invoice_total, 0) AS billed_total, coalesce(net_paid, 0) AS net_paid
        FROM billed FULL JOIN paid USING (currency) ORDER BY currency
    """), {'institution': institution_id}).all()


def dashboard_details():
    role = g.membership.role
    if role == 'patient':
        from Med.MedWebsite.controllers.overview import overview_context
        from Med.MedWebsite.controllers.medications import medication_context
        patient = db.session.scalar(patient_scope().limit(1))
        if patient is None:
            return {}
        context = overview_context(patient)
        rows = list(db.session.scalars(documents_query(patient).order_by(
            PatientDocument.document_date.desc(), PatientDocument.id.desc()).limit(5)))
        medications = medication_context(patient)
        audit_views('patient_overview', [patient])
        audit_views('patient_document', rows)
        audit_views('medication_record', medications['medication_current'])
        return dict(patient=patient, released_documents=rows, categories=CATEGORIES, **context, **medications)
    patients = patient_scope()
    patient_ids = patients.with_only_columns(Patient.id)
    if role == 'dr_assist':
        query = request.args.get('patient_query', '').strip()[:100]
        if query:
            pattern = '%' + query.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
            patients = patients.where(Patient.name.ilike(pattern, escape='!'))
        page = max(1, min(request.args.get('patient_page', default=1, type=int), 10000))
        rows = list(db.session.scalars(patients.order_by(Patient.name, Patient.id).offset((page - 1) * 10).limit(11)))
        items = rows[:10]
        ids = [row.id for row in items]
        aid = {row.patient_id: row for row in db.session.execute(select(PatientOverview.patient_id,
            PatientOverview.aid_scheme, PatientOverview.aid_plan).where(
            PatientOverview.institution_id == g.membership.institution_id, PatientOverview.patient_id.in_(ids)))}
        counts = dict(db.session.execute(select(PatientDocument.patient_id, func.count(PatientDocument.category.distinct()))
            .where(PatientDocument.institution_id == g.membership.institution_id, PatientDocument.patient_id.in_(ids),
                PatientDocument.category.in_(COMPLETENESS_CATEGORIES), *downloadable_conditions())
            .group_by(PatientDocument.patient_id)).all())
        audit_views('patient', items)
        return dict(assigned_patients=items, patient_more=len(rows) > 10, patient_page=page, patient_query=query,
                    aid=aid, document_counts=counts, required_documents=len(COMPLETENESS_CATEGORIES))
    if role == 'admin':
        institution = g.membership.institution_id
        bookings = dict(db.session.execute(select(BookingRequest.status, func.count(BookingRequest.id)).where(
            BookingRequest.institution_id == institution).group_by(BookingRequest.status)).all())
        counts = completeness(patient_ids)
        return dict(admin_documents=[(CATEGORIES[key], counts.get(key, 0)) for key in COMPLETENESS_CATEGORIES],
                    booking_counts=sorted(bookings.items()), finance=financial_totals(institution))
    return {}
