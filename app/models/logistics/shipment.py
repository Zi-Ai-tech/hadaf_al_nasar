from app.constants import ShipmentStatus  # noqa: F401
from datetime import datetime
from sqlalchemy.orm import relationship
from app import db
from app.models.core.base import BaseModel
from app.models.logistics.shipment_flow import ShipmentStatusFlow



class Shipment(ShipmentStatusFlow, BaseModel):
    __tablename__ = 'shipment'

    tracking_number = db.Column(db.String(50), unique=True, nullable=False)
    status = db.Column(db.String(20), default='pending')
    customer_id = db.Column(db.Integer, db.ForeignKey('customer.id'), nullable=True)

    # ── New operational fields (Phase 1) ────────────────────
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=True)
    assigned_vehicle_id = db.Column(
        db.Integer, db.ForeignKey('vehicle.id'), nullable=True,
    )
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    origin_location = db.Column(db.String(200), nullable=True)
    destination_location = db.Column(db.String(200), nullable=True)
    weight_kg = db.Column(db.Float, nullable=True)
    volume_m3 = db.Column(db.Float, nullable=True)

    estimated_delivery_date = db.Column(db.Date, nullable=True)
    delivered_at = db.Column(db.DateTime, nullable=True)
    cancellation_reason = db.Column(db.Text, nullable=True)
    internal_notes = db.Column(db.Text, nullable=True)

    # ── Relationships ───────────────────────────────────────
    customer = relationship("Customer", back_populates="shipments")
    project = relationship("Project", backref="shipments")
    assigned_vehicle = relationship("Vehicle", backref="assigned_shipments")
    creator = relationship("User", foreign_keys=[created_by])

    driver_assignments = relationship(
        "DriverAssignment", back_populates="shipment",
        cascade="all, delete-orphan",
    )
    items = relationship(
        "ShipmentItem", back_populates="shipment",
        cascade="all, delete-orphan",
    )
    routes = relationship(
        "ShipmentRoute", back_populates="shipment",
        cascade="all, delete-orphan",
    )
    events = relationship(
        "ShipmentEvent", back_populates="shipment",
        cascade="all, delete-orphan",
    )
    status_history = relationship(
        "ShipmentStatusHistory", back_populates="shipment",
        cascade="all, delete-orphan",
    )
    documents = relationship(
        "ShipmentDocument", back_populates="shipment",
        cascade="all, delete-orphan",
    )

    # ── Invoice lookups (idempotent — Invoice.shipment_id is 1:1) ─
    @property
    def invoice(self):
        from app.models.finance.invoice import Invoice
        if not self.id:
            return None
        return Invoice.query.filter_by(shipment_id=self.id).first()

    @property
    def has_invoice(self):
        return self.invoice is not None

    # ── Tracking number generation ──────────────────────────
    @classmethod
    def generate_tracking_number(cls):
        today = datetime.utcnow().strftime('%Y%m%d')
        prefix = f'SHP-{today}-'
        last = cls.query.filter(
            cls.tracking_number.like(f'{prefix}%')
        ).order_by(cls.tracking_number.desc()).first()

        seq = 1
        if last:
            try:
                seq = int(last.tracking_number.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = 1
        return f'{prefix}{seq:04d}'

    def __init__(self, **kwargs):
        if 'tracking_number' not in kwargs:
            kwargs['tracking_number'] = self.generate_tracking_number()
        super().__init__(**kwargs)

    def get_customer_name(self):
        return self.customer.company_name if self.customer else None

    def __repr__(self):
        return f"<Shipment {self.tracking_number}>"


# ═════════════════════════════════════════════════════════════
# Supporting models — unchanged from your current file
# ═════════════════════════════════════════════════════════════

class DriverAssignment(BaseModel):
    __tablename__ = 'driver_assignment'
    driver_id = db.Column(db.Integer, db.ForeignKey('driver.id'))
    shipment_id = db.Column(db.Integer, db.ForeignKey('shipment.id'))
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow)
    shipment = relationship("Shipment", back_populates="driver_assignments")
    driver = relationship("Driver", backref="driver_assignments")


class ShipmentItem(BaseModel):
    __tablename__ = 'shipment_item'
    shipment_id = db.Column(db.Integer, db.ForeignKey('shipment.id'))
    description = db.Column(db.Text, nullable=False)
    quantity = db.Column(db.Integer, default=1)
    shipment = relationship("Shipment", back_populates="items")


class ShipmentRoute(BaseModel):
    __tablename__ = 'shipment_route'
    shipment_id = db.Column(db.Integer, db.ForeignKey('shipment.id'))
    from_location = db.Column(db.String(100), nullable=False)
    to_location = db.Column(db.String(100), nullable=False)
    shipment = relationship("Shipment", back_populates="routes")


class ShipmentEvent(BaseModel):
    __tablename__ = 'shipment_event'
    shipment_id = db.Column(db.Integer, db.ForeignKey('shipment.id'))
    event_type = db.Column(db.String(50), nullable=False)
    description = db.Column(db.Text, nullable=True)
    event_time = db.Column(db.DateTime, default=datetime.utcnow)
    shipment = relationship("Shipment", back_populates="events")


class ShipmentStatusHistory(BaseModel):
    __tablename__ = 'shipment_status_history'
    shipment_id = db.Column(db.Integer, db.ForeignKey('shipment.id'))
    status = db.Column(db.String(50), nullable=False)
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)
    changed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    shipment = relationship("Shipment", back_populates="status_history")


class ShipmentDocument(BaseModel):
    __tablename__ = 'shipment_document'
    shipment_id = db.Column(
        db.Integer, db.ForeignKey('shipment.id'), nullable=False,
    )
    document_type = db.Column(db.String(50), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)
    uploaded_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    shipment = relationship("Shipment", back_populates="documents")