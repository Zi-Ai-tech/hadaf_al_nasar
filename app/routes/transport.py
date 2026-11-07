from app.services.transport_service import (
    TransportAssignmentService,
    TransportAssignmentError,
)

"""Transport Operations — shipments, vehicles, tracking."""
import os
from datetime import datetime, date
from flask import (
    Blueprint, render_template, request, flash, redirect, url_for,
    current_app, abort,
)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename


transport_bp = Blueprint('transport', __name__)


# ─────────────────────────────────────────────────────────────
# Model helpers (lazy imports — same pattern as other blueprints)
# ─────────────────────────────────────────────────────────────
def _models():
    from app import db
    from app.models.logistics.shipment import (
        Shipment, ShipmentDocument,
    )
    from app.models.logistics.vehicle import Vehicle
    from app.models.core.customer import Customer
    from app.models.wps.project import Project
    from app.models.finance.invoice import Invoice
    return {
        'db': db,
        'Shipment': Shipment,
        'ShipmentDocument': ShipmentDocument,
        'Vehicle': Vehicle,
        'Customer': Customer,
        'Project': Project,
        'Invoice': Invoice,
    }


# ─────────────────────────────────────────────────────────────
# Shipments — list
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/transport/shipments')
@login_required
def shipments():
    m = _models()
    Shipment = m['Shipment']

    status = request.args.get('status') or 'all'
    page = request.args.get('page', 1, type=int)

    q = Shipment.query
    if status != 'all':
        q = q.filter(Shipment.status == status)

    paginated = q.order_by(
        Shipment.created_at.desc()
    ).paginate(page=page, per_page=20, error_out=False)

    counts = {
        'pending':          Shipment.query.filter_by(status='pending').count(),
        'in_transit':       Shipment.query.filter_by(status='in_transit').count(),
        'out_for_delivery': Shipment.query.filter_by(status='out_for_delivery').count(),
        'delivered':        Shipment.query.filter_by(status='delivered').count(),
        'cancelled':        Shipment.query.filter_by(status='cancelled').count(),
    }

    return render_template(
        'transport/shipments.html',
        shipments=paginated,
        counts=counts,
        current_status=status,
        customers=m['Customer'].query.filter_by(is_active=True).order_by(
            m['Customer'].company_name
        ).all(),
        projects=m['Project'].query.filter_by(status='active').all(),
    )


# ─────────────────────────────────────────────────────────────
# Shipments — create (POST from modal on list page)
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/transport/shipments/create', methods=['POST'])
@login_required
def shipment_create():
    m = _models()
    db = m['db']
    Shipment = m['Shipment']

    customer_id = request.form.get('customer_id', type=int)
    if not customer_id:
        flash('Please select a customer.', 'danger')
        return redirect(url_for('transport.shipments'))

    def _float(name):
        val = request.form.get(name)
        if not val:
            return None
        try:
            return float(val)
        except ValueError:
            return None

    def _date(name):
        val = request.form.get(name)
        if not val:
            return None
        try:
            return datetime.strptime(val, '%Y-%m-%d').date()
        except ValueError:
            return None

    shipment = Shipment(
        customer_id=customer_id,
        project_id=request.form.get('project_id', type=int) or None,
        origin_location=request.form.get('origin_location') or None,
        destination_location=request.form.get('destination_location') or None,
        weight_kg=_float('weight_kg'),
        volume_m3=_float('volume_m3'),
        estimated_delivery_date=_date('estimated_delivery_date'),
        internal_notes=request.form.get('internal_notes') or None,
        created_by=current_user.id,
    )
    db.session.add(shipment)
    db.session.commit()

    flash(
        f'Shipment {shipment.tracking_number} created.',
        'success',
    )
    return redirect(url_for(
        'transport.shipment_detail', shipment_id=shipment.id,
    ))


# ─────────────────────────────────────────────────────────────
# Shipments — detail
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/transport/shipments/<int:shipment_id>')
@login_required
def shipment_detail(shipment_id):
    m = _models()
    shipment = m['Shipment'].query.get_or_404(shipment_id)

    history = sorted(
        shipment.status_history or [],
        key=lambda h: h.changed_at,
    )

    try:
        vehicles_available = TransportAssignmentService.available_vehicles(shipment)
        drivers_available = TransportAssignmentService.available_drivers(shipment)
    except Exception as e:
        current_app.logger.warning("Availability lookup failed: %s", e)
        vehicles_available, drivers_available = [], []

    return render_template(
        'transport/shipment_detail.html',
        shipment=shipment,
        available_transitions=shipment.available_transitions(),
        history=history,
        documents=shipment.documents or [],
        vehicles_available=vehicles_available,
        drivers_available=drivers_available,
    )
# ─────────────────────────────────────────────────────────────
# Shipments — transition status
# ─────────────────────────────────────────────────────────────
@transport_bp.route(
    '/transport/shipments/<int:shipment_id>/transition',
    methods=['POST'],
)
@login_required
def shipment_transition(shipment_id):
    from app.exceptions import BusinessRuleError
    m = _models()
    shipment = m['Shipment'].query.get_or_404(shipment_id)

    new_status = (request.form.get('status') or '').strip()
    reason = request.form.get('reason')

    try:
        shipment.transition_to(
            new_status,
            changed_by=current_user.id,
            reason=reason,
        )
        flash(f'Shipment is now "{new_status.replace("_", " ").title()}".', 'success')
    except BusinessRuleError as e:
        flash(str(e), 'danger')
    except Exception as e:
        current_app.logger.exception("Shipment transition failed: %s", e)
        flash(f'Could not update shipment: {e}', 'danger')

    return redirect(url_for(
        'transport.shipment_detail', shipment_id=shipment_id,
    ))


# ─────────────────────────────────────────────────────────────
# Shipments — assign vehicle
# ─────────────────────────────────────────────────────────────
@transport_bp.route(
    '/transport/shipments/<int:shipment_id>/assign',
    methods=['POST'],
)
@login_required
def shipment_assign(shipment_id):
    m = _models()
    shipment = m['Shipment'].query.get_or_404(shipment_id)

    vehicle_id = request.form.get('vehicle_id', type=int) or None
    driver_id = request.form.get('driver_id', type=int) or None

    if not vehicle_id and not driver_id:
        flash('Choose at least a vehicle or a driver.', 'danger')
        return redirect(url_for('transport.shipment_detail', shipment_id=shipment_id))

    try:
        TransportAssignmentService.assign(
            shipment,
            vehicle_id=vehicle_id,
            driver_id=driver_id,
            assigned_by=current_user.id,
        )
        parts = []
        if vehicle_id: parts.append('vehicle')
        if driver_id:  parts.append('driver')
        flash(f'Assigned {" and ".join(parts)} to the shipment.', 'success')
    except TransportAssignmentError as e:
        flash(str(e), 'danger')
    except Exception as e:
        current_app.logger.exception("Assignment failed: %s", e)
        flash(f'Could not assign: {e}', 'danger')

    return redirect(url_for('transport.shipment_detail', shipment_id=shipment_id))


# ─────────────────────────────────────────────────────────────
# Shipments — upload POD
# ─────────────────────────────────────────────────────────────
@transport_bp.route(
    '/transport/shipments/<int:shipment_id>/pod',
    methods=['POST'],
)
@login_required
def shipment_upload_pod(shipment_id):
    m = _models()
    db = m['db']
    shipment = m['Shipment'].query.get_or_404(shipment_id)
    ShipmentDocument = m['ShipmentDocument']

    file = request.files.get('pod_file')
    if not file or not file.filename:
        flash('Please choose a file.', 'danger')
        return redirect(url_for('transport.shipment_detail', shipment_id=shipment_id))

    doc_type = request.form.get('document_type') or 'pod_signature'
    filename = secure_filename(file.filename)
    folder = os.path.join(
        current_app.root_path, 'static', 'uploads', 'shipments', str(shipment.id),
    )
    os.makedirs(folder, exist_ok=True)
    filepath = os.path.join(folder, filename)
    file.save(filepath)

    doc = ShipmentDocument(
        shipment_id=shipment.id,
        document_type=doc_type,
        filename=filename,
        file_path=os.path.relpath(filepath, current_app.root_path),
        uploaded_by=current_user.id,
    )
    db.session.add(doc)
    db.session.commit()

    flash('Proof-of-delivery uploaded.', 'success')
    return redirect(url_for('transport.shipment_detail', shipment_id=shipment_id))


# ─────────────────────────────────────────────────────────────
# Vehicles — fleet overview
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/transport/vehicles')
@login_required
def vehicles():
    m = _models()
    Vehicle = m['Vehicle']

    vehicles_list = Vehicle.query.filter_by(is_active=True).order_by(
        Vehicle.registration_number,
    ).all()

    counts = {
        'available':   sum(1 for v in vehicles_list if v.status == 'available'),
        'in_use':      sum(1 for v in vehicles_list if v.status == 'in_use'),
        'maintenance': sum(1 for v in vehicles_list if v.status == 'maintenance'),
    }

    return render_template(
        'transport/vehicles.html',
        vehicles=vehicles_list,
        counts=counts,
    )


# ─────────────────────────────────────────────────────────────
# Public tracking (no auth)
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/track/<tracking_number>')
def track(tracking_number):
    m = _models()
    shipment = m['Shipment'].query.filter_by(
        tracking_number=tracking_number,
    ).first()
    if not shipment:
        abort(404)

    history = sorted(
        shipment.status_history or [],
        key=lambda h: h.changed_at,
    )

    return render_template(
        'transport/track.html',
        shipment=shipment,
        history=history,
    )

# ─────────────────────────────────────────────────────────────
# Vehicles — create (modal on vehicles list page)
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/transport/vehicles/create', methods=['POST'])
@login_required
def vehicle_create():
    m = _models()
    db = m['db']
    Vehicle = m['Vehicle']

    def _req(name):
        return (request.form.get(name) or '').strip() or None

    def _float(name):
        v = request.form.get(name)
        if not v: return None
        try: return float(v)
        except ValueError: return None

    def _date(name):
        v = request.form.get(name)
        if not v: return None
        try: return datetime.strptime(v, '%Y-%m-%d').date()
        except ValueError: return None

    def _int(name):
        v = request.form.get(name)
        if not v: return None
        try: return int(v)
        except ValueError: return None

    required = ['registration_number', 'make', 'model', 'year',
                'vehicle_type', 'registration_expiry', 'insurance_expiry']
    missing = [f for f in required if not _req(f)]
    if missing:
        flash(
            'Missing required field(s): ' +
            ', '.join(f.replace('_', ' ') for f in missing),
            'danger',
        )
        return redirect(url_for('transport.vehicles'))

    vehicle = Vehicle(
        registration_number=_req('registration_number').upper(),
        make=_req('make'),
        model=_req('model'),
        year=_int('year'),
        vehicle_type=_req('vehicle_type'),
        capacity_kg=_float('capacity_kg'),
        capacity_volume=_float('capacity_volume'),
        registration_expiry=_date('registration_expiry'),
        insurance_expiry=_date('insurance_expiry'),
        current_odometer=_float('current_odometer') or 0.0,
        status='available',
        is_active=True,
        notes=_req('notes'),
    )
    try:
        db.session.add(vehicle)
        db.session.commit()
        flash(f'Vehicle {vehicle.registration_number} added.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Could not create vehicle: {e}', 'danger')

    return redirect(url_for('transport.vehicles'))


# ─────────────────────────────────────────────────────────────
# Drivers — list + create
# ─────────────────────────────────────────────────────────────
@transport_bp.route('/transport/drivers')
@login_required
def drivers():
    try:
        from app.models.logistics.driver import Driver
        drivers_list = Driver.query.filter_by(is_active=True).order_by(
            Driver.name
        ).all()
    except Exception as e:
        current_app.logger.warning("Driver list failed: %s", e)
        drivers_list = []

    counts = {
        'available': sum(1 for d in drivers_list
                         if getattr(d, 'status', 'available') == 'available'),
        'on_trip':   sum(1 for d in drivers_list
                         if getattr(d, 'status', '') == 'on_trip'),
    }

    return render_template(
        'transport/drivers.html',
        drivers=drivers_list,
        counts=counts,
    )

@transport_bp.route('/transport/drivers/create', methods=['POST'])
@login_required
def driver_create():
    """Schema-adaptive create with pre-flight validation of NOT NULL columns."""
    from app import db
    try:
        from app.models.logistics.driver import Driver
    except Exception as e:
        flash(f'Driver model unavailable: {e}', 'danger')
        return redirect(url_for('transport.drivers'))

    table = Driver.__table__
    valid_cols = {c.name: c for c in table.columns}
    skip = {'id', 'created_at', 'updated_at', 'deleted_at', 'is_deleted'}

    # ── Introspect: which NOT NULL columns have no default and need input?
    required_fields = []
    for name, col in valid_cols.items():
        if name in skip:
            continue
        if col.nullable:
            continue
        # Skip auto-generated columns
        if col.default is not None or col.server_default is not None:
            continue
        if col.autoincrement or (col.primary_key and col.autoincrement):
            continue
        required_fields.append(name)

    # ── Pre-flight: any missing before we hit the DB?
    missing = [f for f in required_fields if not (request.form.get(f) or '').strip()]
    if missing:
        readable = ', '.join(f.replace('_', ' ').title() for f in missing)
        flash(f'Missing required field(s): {readable}', 'danger')
        return redirect(url_for('transport.drivers'))

    # ── Coerce form values based on column type
    data = {}
    for field, col in valid_cols.items():
        if field in skip:
            continue
        if field not in request.form:
            continue
        raw = request.form.get(field)
        if raw is None:
            continue
        raw = raw.strip() if isinstance(raw, str) else raw

        type_name = type(col.type).__name__.lower()

        if 'datetime' in type_name:
            data[field] = None
            if raw:
                try:
                    data[field] = datetime.strptime(raw, '%Y-%m-%dT%H:%M')
                except ValueError:
                    data[field] = None
        elif 'date' in type_name:
            data[field] = None
            if raw:
                try:
                    data[field] = datetime.strptime(raw, '%Y-%m-%d').date()
                except ValueError:
                    data[field] = None
        elif 'boolean' in type_name:
            data[field] = str(raw).lower() in ('true', '1', 'on', 'yes')
        elif 'int' in type_name:
            data[field] = None
            if raw:
                try:
                    data[field] = int(raw)
                except ValueError:
                    data[field] = None
        elif 'float' in type_name or 'numeric' in type_name:
            data[field] = None
            if raw:
                try:
                    data[field] = float(raw)
                except ValueError:
                    data[field] = None
        else:
            data[field] = raw or None

    # ── Defaults for common lifecycle columns
    if 'status' in valid_cols and 'status' not in data:
        data['status'] = 'available'
    if 'is_active' in valid_cols and 'is_active' not in data:
        data['is_active'] = True

    if not data.get('name'):
        flash('Driver name is required.', 'danger')
        return redirect(url_for('transport.drivers'))

    try:
        drv = Driver(**data)
        db.session.add(drv)
        db.session.commit()
        flash(f'Driver {drv.name} added.', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.exception("Driver create failed: %s", e)
        flash(f'Could not create driver: {e}', 'danger')

    return redirect(url_for('transport.drivers'))