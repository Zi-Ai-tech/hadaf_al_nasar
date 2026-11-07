#C:\Users\PC\hadaf_al_nasar\app\models\logistics\shipment_flow.py
"""
Shipment state machine — enforces valid transitions, records audit trail,
and triggers Phase 2 / Phase 3 side effects.

Import into Shipment via:
    from app.models.logistics.shipment_flow import ShipmentStatusFlow
    class Shipment(ShipmentStatusFlow, BaseModel):
        ...
"""
from datetime import datetime


class ShipmentStatusFlow:
    """
    Mixin providing guarded state transitions for Shipment.

    Never set Shipment.status directly — call transition_to() instead.
    """

    ALLOWED = {
        'pending':           {'picked_up', 'cancelled'},
        'picked_up':         {'in_transit', 'cancelled'},
        'in_transit':        {'at_warehouse', 'out_for_delivery', 'cancelled'},
        'at_warehouse':      {'out_for_delivery', 'cancelled'},
        'out_for_delivery':  {'delivered', 'cancelled'},
        'delivered':         set(),   # terminal
        'cancelled':         set(),   # terminal
    }

    ACTIVE_ON_VEHICLE = {'picked_up', 'in_transit', 'at_warehouse', 'out_for_delivery'}
    TERMINAL_STATES = {'delivered', 'cancelled'}

    # ─────────────────────────────────────────────────────────
    # Introspection
    # ─────────────────────────────────────────────────────────
    def can_transition(self, new_status):
        return new_status in self.ALLOWED.get(self.status, set())

    def available_transitions(self):
        return sorted(self.ALLOWED.get(self.status, set()))

    # ─────────────────────────────────────────────────────────
    # Core transition
    # ─────────────────────────────────────────────────────────
    def transition_to(self, new_status, *, changed_by, reason=None):
        """
        Guarded state transition with audit + side effects.

        Raises BusinessRuleError on invalid transitions or missing pre-requisites.
        """
        from app.exceptions import BusinessRuleError
        from app import db
        from app.models.logistics.shipment import ShipmentStatusHistory

        if not self.can_transition(new_status):
            raise BusinessRuleError(
                f"Cannot move shipment from '{self.status}' to '{new_status}'. "
                f"Allowed: {', '.join(self.available_transitions()) or 'none'}"
            )

        old_status = self.status

        # ── Pre-conditions per target state ───────────────
        if new_status == 'delivered':
            self._require_pod()
            self.delivered_at = datetime.utcnow()

        if new_status == 'cancelled':
            if not reason or not reason.strip():
                raise BusinessRuleError(
                    "A cancellation reason is required."
                )
            self.cancellation_reason = reason.strip()

        # ── Persist state + audit row ──────────────────────
        self.status = new_status
        history = ShipmentStatusHistory(
            shipment_id=self.id,
            status=new_status,
            changed_at=datetime.utcnow(),
            changed_by=changed_by,
        )
        db.session.add(history)

        # ── Phase 2 hook: auto-create draft invoice on delivery ──
        if new_status == 'delivered':
            self._ensure_draft_invoice()

        # ── Phase 3 hook: sync vehicle status ───────────────
        self._sync_vehicle_status(old_status, new_status)

        # Commit everything atomically
        return self.save()

    # ─────────────────────────────────────────────────────────
    # Phase 2 hook — invoice auto-creation
    # ─────────────────────────────────────────────────────────
    def _ensure_draft_invoice(self):
        """
        Create a DRAFT invoice for this shipment if one doesn't already exist.

        Idempotent: subsequent calls do nothing. Runs on 'delivered'.
        Skips silently if there's no customer (cannot bill anonymously).
        """
        from app import db
        from app.models.finance.invoice import Invoice
        import logging

        log = logging.getLogger(__name__)

        if not self.customer_id:
            log.warning(
                "Shipment %s delivered with no customer — cannot auto-invoice.",
                self.tracking_number,
            )
            return None

        existing = Invoice.query.filter_by(shipment_id=self.id).first()
        if existing:
            return existing

        try:
            inv = Invoice(
                customer_id=self.customer_id,
                shipment_id=self.id,
                status='draft',
                payment_terms=getattr(self.customer, 'payment_terms', None) or 'NET30',
                description=f'Freight charges — shipment {self.tracking_number}',
            )
            db.session.add(inv)
            db.session.flush()  # ensure invoice.id exists for downstream use
            return inv
        except Exception as e:
            # Never fail the transition because invoicing failed —
            # the ops team can create the invoice manually.
            log.exception(
                "Auto-invoice creation failed for shipment %s: %s",
                self.tracking_number, e,
            )
            return None

    # ─────────────────────────────────────────────────────────
    # Phase 3 hook — vehicle status sync
    # ─────────────────────────────────────────────────────────
    def _sync_vehicle_status(self, old_status, new_status):
        """
        Keep Vehicle + Driver state in step with the shipment lifecycle:
          - entering an active operational state → vehicle 'in_use'
          - entering a terminal state           → release vehicle + drivers
        """
        # Activate vehicle on first operational state
        if new_status in self.ACTIVE_ON_VEHICLE:
            v = self.assigned_vehicle
            if v is not None and getattr(v, 'status', None) == 'available':
                v.status = 'in_use'

        # Release everything on terminal
        elif new_status in self.TERMINAL_STATES:
            try:
                from app.services.transport_service import (
                    TransportAssignmentService,
                )
                TransportAssignmentService.release(self)
            except Exception as exc:
                import logging
                logging.getLogger(__name__).exception(
                    "Auto-release failed for shipment %s: %s",
                    self.tracking_number, exc,
                )

    # ─────────────────────────────────────────────────────────
    # Pre-condition helpers
    # ─────────────────────────────────────────────────────────
    def _require_pod(self):
        from app.exceptions import BusinessRuleError
        has_pod = any(
            d.document_type in ('pod_signature', 'pod_photo', 'pod_document')
            for d in (self.documents or [])
        )
        if not has_pod:
            raise BusinessRuleError(
                "Upload a proof-of-delivery document before marking as delivered."
            )