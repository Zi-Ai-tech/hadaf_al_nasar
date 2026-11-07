"""Transport Operations — vehicle/driver assignment business logic.

All assignment rules live here. Routes call `assign()`; the state machine
calls `release()` on terminal transitions. Any future entry point (CLI,
REST API, automated scheduler) MUST go through this service so guards
cannot be bypassed.
"""
import logging
from datetime import date

log = logging.getLogger(__name__)


class TransportAssignmentError(Exception):
    """Raised when an assignment violates a business rule."""


class TransportAssignmentService:
    """Stateless service — all methods are classmethods."""

    TERMINAL_STATES = ('delivered', 'cancelled')
    ACTIVE_STATES = ('picked_up', 'in_transit', 'at_warehouse', 'out_for_delivery')

    # ═════════════════════════════════════════════════════════
    # Guard checks
    # ═════════════════════════════════════════════════════════
    @classmethod
    def vehicle_guard_failures(cls, vehicle, shipment):
        """Return list of human-readable reasons the vehicle cannot be
        assigned. Empty list → OK."""
        from app.models.logistics.shipment import Shipment

        if vehicle is None:
            return ["Vehicle not found."]

        reasons = []
        reg = getattr(vehicle, 'registration_number', '?')

        # 1. Active
        if not getattr(vehicle, 'is_active', True):
            reasons.append(f"Vehicle {reg} is deactivated.")

        # 2. Status — 'available' or already 'in_use' (re-assign case)
        status = getattr(vehicle, 'status', None)
        if status not in ('available', 'in_use'):
            reasons.append(
                f"Vehicle {reg} is '{status}'. Only 'available' vehicles "
                f"can be assigned."
            )

        # 3. Legal road-worthiness
        today = date.today()
        reg_exp = getattr(vehicle, 'registration_expiry', None)
        if reg_exp and reg_exp < today:
            reasons.append(f"Vehicle {reg} registration expired on {reg_exp}.")
        ins_exp = getattr(vehicle, 'insurance_expiry', None)
        if ins_exp and ins_exp < today:
            reasons.append(f"Vehicle {reg} insurance expired on {ins_exp}.")

        # 4. Capacity — both weight AND volume
        cap_kg = getattr(vehicle, 'capacity_kg', None)
        ship_kg = getattr(shipment, 'weight_kg', None)
        if cap_kg and ship_kg and ship_kg > cap_kg:
            reasons.append(
                f"Cargo weight ({ship_kg:g} kg) exceeds {reg} capacity ({cap_kg:g} kg)."
            )
        cap_vol = getattr(vehicle, 'capacity_volume', None)
        ship_vol = getattr(shipment, 'volume_m3', None)
        if cap_vol and ship_vol and ship_vol > cap_vol:
            reasons.append(
                f"Cargo volume ({ship_vol:g} m³) exceeds {reg} capacity ({cap_vol:g} m³)."
            )

        # 5. Double-booking — no other non-terminal shipment
        conflict = Shipment.query.filter(
            Shipment.assigned_vehicle_id == vehicle.id,
            Shipment.id != shipment.id,
            ~Shipment.status.in_(cls.TERMINAL_STATES),
        ).first()
        if conflict:
            reasons.append(
                f"Vehicle {reg} is already on shipment {conflict.tracking_number} "
                f"({conflict.status})."
            )

        return reasons

    @classmethod
    def driver_guard_failures(cls, driver, shipment):
        """Return list of reasons the driver cannot be assigned."""
        if driver is None:
            return ["Driver not found."]

        reasons = []
        name = getattr(driver, 'name', f'#{driver.id}')

        if not getattr(driver, 'is_active', True):
            reasons.append(f"Driver {name} is deactivated.")

        status = getattr(driver, 'status', None)
        if status and status not in ('available', 'on_trip'):
            reasons.append(
                f"Driver {name} is '{status}'. Only available drivers can be assigned."
            )

        lic_exp = getattr(driver, 'license_expiry_date', None)
        if lic_exp and lic_exp < date.today():
            reasons.append(f"Driver {name} license expired on {lic_exp}.")

        # Double-booking via DriverAssignment
        try:
            from app.models.logistics.shipment import Shipment, DriverAssignment
            from app import db
            conflict = (
                db.session.query(Shipment)
                .join(DriverAssignment, DriverAssignment.shipment_id == Shipment.id)
                .filter(
                    DriverAssignment.driver_id == driver.id,
                    Shipment.id != shipment.id,
                    ~Shipment.status.in_(cls.TERMINAL_STATES),
                )
                .first()
            )
            if conflict:
                reasons.append(
                    f"Driver {name} is already on shipment "
                    f"{conflict.tracking_number} ({conflict.status})."
                )
        except Exception as exc:
            log.warning("Driver conflict check failed: %s", exc)

        return reasons

    # ═════════════════════════════════════════════════════════
    # Assign
    # ═════════════════════════════════════════════════════════
    @classmethod
    def assign(cls, shipment, *, vehicle_id=None, driver_id=None, assigned_by=None):
        """
        Atomically assign vehicle AND driver. Raises TransportAssignmentError
        if any guard fails — nothing is written in that case.

        Coupling rule: vehicle and driver are always assigned together.
        - New assignment: both must be supplied.
        - Reassignment: changing only one field is allowed, provided the
          other is already present on the shipment.

        After a successful call, the shipment will either have BOTH a
        vehicle and a driver, or NEITHER. Half-assigned states are
        impossible.
        """
        from app import db
        from app.models.logistics.vehicle import Vehicle
        from app.models.logistics.shipment import DriverAssignment

        if shipment.status in cls.TERMINAL_STATES:
            raise TransportAssignmentError(
                f"Cannot assign to a shipment in '{shipment.status}' state."
            )

        # ── Coupling rule ─────────────────────────────────────
        # Block the trivial "nothing submitted" case.
        if not vehicle_id and not driver_id:
            raise TransportAssignmentError(
                "Please select both a vehicle and a driver."
            )

        # Compute the post-state (existing + incoming) and reject if
        # only one half would be present after the write.
        will_have_vehicle = bool(vehicle_id) or (shipment.assigned_vehicle_id is not None)
        will_have_driver = bool(driver_id) or bool(shipment.driver_assignments)

        if will_have_vehicle != will_have_driver:
            raise TransportAssignmentError(
                "Vehicle and driver must be assigned together. "
                "Please select both."
            )
        # ─────────────────────────────────────────────────────

        # Resolve + validate vehicle
        vehicle = None
        if vehicle_id:
            vehicle = Vehicle.query.get(vehicle_id)
            fails = cls.vehicle_guard_failures(vehicle, shipment)
            if fails:
                raise TransportAssignmentError(" ".join(fails))

        # Resolve + validate driver
        driver = None
        if driver_id:
            try:
                from app.models.logistics.driver import Driver
                driver = Driver.query.get(driver_id)
            except Exception as exc:
                log.warning("Could not import Driver model: %s", exc)
                driver = None
            if driver is None:
                raise TransportAssignmentError("Driver not found.")
            fails = cls.driver_guard_failures(driver, shipment)
            if fails:
                raise TransportAssignmentError(" ".join(fails))

        # Apply vehicle
        if vehicle is not None:
            shipment.assigned_vehicle_id = vehicle.id

        # Apply driver — replace existing assignment(s) for this shipment
        if driver is not None:
            for a in list(shipment.driver_assignments or []):
                db.session.delete(a)
            db.session.add(DriverAssignment(
                shipment_id=shipment.id,
                driver_id=driver.id,
            ))

        shipment.save()

        log.info(
            "Assignment OK — shipment=%s vehicle=%s driver=%s by=%s",
            shipment.tracking_number,
            getattr(vehicle, 'registration_number', None),
            getattr(driver, 'name', None),
            assigned_by,
        )
        return shipment

    # ═════════════════════════════════════════════════════════
    # Release (called on terminal transitions)
    # ═════════════════════════════════════════════════════════
    @classmethod
    def release(cls, shipment):
        """Free vehicle back to 'available' and remove driver assignments.
        Safe to call multiple times; a fully released shipment is a no-op."""
        from app import db

        v = shipment.assigned_vehicle
        if v is not None and getattr(v, 'status', None) == 'in_use':
            v.status = 'available'

        for a in list(shipment.driver_assignments or []):
            try:
                db.session.delete(a)
            except Exception as exc:
                log.warning("Driver release failed: %s", exc)

    # ═════════════════════════════════════════════════════════
    # Discovery helpers for UI
    # ═════════════════════════════════════════════════════════
    @classmethod
    def available_vehicles(cls, shipment):
        """Vehicles passing every guard — for the assign dropdown."""
        from app.models.logistics.vehicle import Vehicle
        candidates = Vehicle.query.filter_by(is_active=True).all()
        return [v for v in candidates if not cls.vehicle_guard_failures(v, shipment)]

    @classmethod
    def available_drivers(cls, shipment):
        from app.models.logistics.driver import Driver
        candidates = Driver.query.filter_by(is_active=True).all()
        return [d for d in candidates if not cls.driver_guard_failures(d, shipment)]