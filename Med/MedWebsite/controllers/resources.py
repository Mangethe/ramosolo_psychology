from datetime import datetime
from flask import abort, g, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from access import ROLE_MATRIX, audit, require_roles
from extensions import db
from medical_services import TZ
from models import Institution
from models.models_medications import ResourceApproval
from . import bp
from .overview import enabled, option

RESOURCES = {
    'sadag-support-groups': ('Support groups', 'SADAG',
        'https://www.sadag.org/index.php?option=com_content&view=article&id=3213:support-groups-running&catid=96&Itemid=430'),
    'akeso-outpatient': ('Outpatient appointment information', 'Netcare Akeso',
        'https://www.netcare.co.za/netcare-akeso/outpatient-appointments'),
}


@bp.get('/med/resources')
@require_roles(*ROLE_MATRIX)
def resources():
    enabled()
    clinician = g.membership.role == 'dr'
    query = select(ResourceApproval).where(ResourceApproval.institution_id == g.membership.institution_id)
    if not clinician:
        query = query.where(ResourceApproval.approved.is_(True))
    reviews = {row.resource_key: row for row in db.session.scalars(query)}
    entries = RESOURCES if clinician else {key: RESOURCES[key] for key in reviews if key in RESOURCES}
    source = request.args.get('source', '')
    if source and source not in {row[1] for row in RESOURCES.values()}:
        abort(400)
    return render_template('medical/resources.html', entries=entries, reviews=reviews, source=source, clinician=clinician)


@bp.post('/med/resources/<key>')
@require_roles('dr')
def review_resource(key):
    enabled()
    if key not in RESOURCES:
        abort(404)
    institution = g.membership.institution_id
    db.session.execute(select(Institution.id).where(Institution.id == institution).with_for_update())
    row = db.session.scalar(select(ResourceApproval).where(ResourceApproval.institution_id == institution,
        ResourceApproval.resource_key == key))
    if row is None:
        row = ResourceApproval(institution_id=institution, resource_key=key)
        db.session.add(row)
    row.actor_id = current_user.id
    row.reviewed_on = datetime.now(TZ).date()
    row.approved = option('action', ('approve', 'withdraw')) == 'approve'
    db.session.flush()
    audit('approve_resource' if row.approved else 'withdraw_resource', 'resource_approval', row.id)
    db.session.commit()
    return redirect(url_for('med.resources'), code=303)
