"""Scope-safe breadcrumb metadata for server-rendered portal pages."""

from flask import g, request, url_for
from flask_login import current_user


PAGE_LABELS = {
    'med.dashboard': 'Overview',
    'med.patients': 'Patients',
    'med.search_patients': 'Patient search',
    'med.patient_detail': 'Patient record',
    'med.appointments': 'Appointments',
    'med.calendar': 'Operational calendar',
    'med.admissions': 'Admissions',
    'med.my_actions': 'My actions',
    'med.my_agreed_actions': 'My agreed actions',
    'med.permission_matrix': 'Roles and permissions',
    'med.referrals': 'Referral tracking',
    'med.coordination_consent': 'Communication consent',
    'med.coordination_policies': 'Approved deadline policies',
    'med.overview': 'Care overview',
    'med.medications': 'Medication history',
    'med.clinical_records': 'Clinical records',
    'med.observations': 'Nursing observations',
    'med.external_practitioners': 'Practitioners',
    'med.patient_permissions': 'Patient permissions',
    'documents.index': 'Documents',
    'documents.preview': 'Document preview',
    'admin.users': 'Users and roles',
    'admin.audit_log': 'Activity log',
    'admin.requests_queue': 'Booking requests',
    'admin.institutions': 'Institutions',
    'auth.security_settings': 'Account security',
    'auth.account_activity': 'Account activity',
}

PATIENT_RECORD_ENDPOINTS = {
    'med.patient_detail', 'med.overview', 'med.medications', 'med.clinical_records',
    'med.observations', 'med.external_practitioners', 'med.patient_permissions',
    'med.care_plan', 'documents.index', 'documents.preview', 'documents.download',
    'documents.pdf', 'documents.image',
}


def portal_breadcrumbs():
    """Return only named-route ancestors that are valid for the active role."""
    endpoint = request.endpoint or ''
    label = PAGE_LABELS.get(endpoint, endpoint.rsplit('.', 1)[-1].replace('_', ' ').title())
    membership = getattr(g, 'membership', None)
    if membership and membership.institution.kind == 'medical':
        overview = {'label': 'Overview', 'url': url_for('med.dashboard')}
        if endpoint == 'med.dashboard':
            return [{'label': label, 'url': None}]
        patient_id = (request.view_args or {}).get('patient_id')
        if endpoint in PATIENT_RECORD_ENDPOINTS and patient_id is not None:
            trail = [overview]
            if membership.role != 'patient':
                trail.append({'label': 'Patients', 'url': url_for('med.patients')})
                if endpoint != 'med.patient_detail':
                    trail.append({'label': 'Patient record',
                                  'url': url_for('med.patient_detail', patient_id=patient_id)})
            trail.append({'label': label, 'url': None})
            return trail
        return [overview, {'label': label, 'url': None}]
    if current_user.is_authenticated:
        return [{'label': 'Institutions', 'url': url_for('admin.institutions')},
                {'label': label, 'url': None}]
    return [{'label': label, 'url': None}]
