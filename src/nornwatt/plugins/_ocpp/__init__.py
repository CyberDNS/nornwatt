"""OCPP 1.6J central system shared by all ``ocpp`` wallbox devices."""

from .server import (
    PLUGGED_STATUSES,
    ChargePointSession,
    ConnectorState,
    OcppCentralSystem,
    get_central_system,
    stop_central_systems,
)

HOME_NETWORK_ONLY = True
"""The wallboxes connect to Nornwatt from the home network; no online service
(``core/online_services``)."""

__all__ = [
    "HOME_NETWORK_ONLY",
    "PLUGGED_STATUSES",
    "ChargePointSession",
    "ConnectorState",
    "OcppCentralSystem",
    "get_central_system",
    "stop_central_systems",
]
