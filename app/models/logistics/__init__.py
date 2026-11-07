"""Logistics models package.

Exports every model and enum that other parts of the app expects under
`from app.models.logistics import ...`.

Imports are tolerant: if a name has been moved to app.constants or renamed,
the package still loads — it simply doesn't re-export that name.
"""
import logging

_log = logging.getLogger(__name__)

# Names we try to re-export from each source module.
_SHIPMENT_MODELS = [
    'Shipment',
    'DriverAssignment',
    'ShipmentItem',
    'ShipmentRoute',
    'ShipmentEvent',
    'ShipmentStatusHistory',
    'ShipmentDocument',
]
_VEHICLE_MODELS = [
    'Vehicle',
    'VehicleMaintenance',
    'FuelRecord',
]
_CONSTANTS = [
    'ShipmentStatus',
    'ShipmentType',
    'ShipmentPriority',
]


def _export_from(module_path, names):
    """Import `module_path`, export any of `names` that it defines."""
    try:
        mod = __import__(module_path, fromlist=names)
    except Exception as exc:
        _log.warning("Could not import %s: %s", module_path, exc)
        return
    for name in names:
        if hasattr(mod, name):
            globals()[name] = getattr(mod, name)


_export_from('app.models.logistics.shipment', _SHIPMENT_MODELS)
_export_from('app.models.logistics.vehicle', _VEHICLE_MODELS)
_export_from('app.constants', _CONSTANTS)

__all__ = (
    [n for n in _SHIPMENT_MODELS + _VEHICLE_MODELS + _CONSTANTS if n in globals()]
)