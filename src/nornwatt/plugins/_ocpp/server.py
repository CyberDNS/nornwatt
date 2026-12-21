"""OCPP 1.6J central system: the WebSocket server wallboxes connect to.

One server per installation (``backends.ocpp``), shared by every ``ocpp``
device.  A wallbox is given ``ws://<host>:<port>/<charge point id>`` as its
backend URL; the last path segment is its identity.  Message types and schema
validation come from the ``ocpp`` library (mobilityhouse), the transport is
``websockets``.

Handled from the box: BootNotification (Accepted, heartbeat every
``HEARTBEAT_S``), Heartbeat, StatusNotification, MeterValues, Authorize,
Start/StopTransaction (plus the status notifications of firmware and
diagnostics, and DataTransfer, which are answered and ignored).  Authorize
and StartTransaction accept every tag, or only those in ``allowed_tags``
when the list is set; the tag a device starts charging with itself is always
accepted.

Once a box has connected, it is asked to send meter values every
``SAMPLE_INTERVAL_S`` with power, energy and the current per phase
(ChangeConfiguration), and for the status of its connectors
(TriggerMessage).  A box that rejects a key keeps its own setting.

The state of each connector is kept by the central system, so it outlives a
reconnect.  Charging profiles and remote starts are sent through
``ChargePointSession`` by the device (``plugins/ocpp/device.py``).

Security: with ``password`` set, a box logs in with HTTP Basic auth (OCPP
Security Profile 1, user name = charge point id).  TLS is left to a reverse
proxy.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import itertools
import logging
import time
from collections.abc import Coroutine, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any
from urllib.parse import unquote, urlparse

from ocpp.routing import on
from ocpp.v16 import ChargePoint as _ChargePoint
from ocpp.v16 import call, call_result
from ocpp.v16.datatypes import (
    ChargingProfile,
    ChargingSchedule,
    ChargingSchedulePeriod,
    IdTagInfo,
)
from ocpp.v16.enums import (
    Action,
    AuthorizationStatus,
    ChargingProfileKindType,
    ChargingProfilePurposeType,
    ChargingRateUnitType,
    DataTransferStatus,
    MessageTrigger,
    RegistrationStatus,
)
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed, NegotiationError
from websockets.http11 import Request, Response
from websockets.typing import Subprotocol

from ...core.config import OcppConfig
from ...core.plugin_registry import SharedPool

_log = logging.getLogger(__name__)

SUBPROTOCOL = Subprotocol("ocpp1.6")
HEARTBEAT_S = 60
#: Without a message for this long, a box counts as offline.
OFFLINE_AFTER_S = 3 * HEARTBEAT_S
SAMPLE_INTERVAL_S = 10
MEASURANDS = "Power.Active.Import,Energy.Active.Import.Register,Current.Import"
#: Fallback when a box rejects ``Current.Import`` (not every meter has it).
MEASURANDS_BASIC = "Power.Active.Import,Energy.Active.Import.Register"
_RETRY_BIND_S = 30

#: Connector states with a car plugged in.
PLUGGED_STATUSES = frozenset(
    {"Preparing", "Charging", "SuspendedEV", "SuspendedEVSE", "Finishing"})

#: Our charging profiles: one fixed id per connector (a profile with the same
#: id replaces the previous one) on this stack level.
PROFILE_ID_BASE = 7300
PROFILE_STACK_LEVEL = 1


def profile_id(connector_id: int) -> int:
    return PROFILE_ID_BASE + connector_id


def _now_iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now(UTC)).isoformat(timespec="seconds").replace("+00:00", "Z")


def charge_point_id_of(path: str) -> str:
    """The charge point id: the last segment of the WebSocket URL's path."""
    return unquote(urlparse(path).path.rstrip("/").rsplit("/", 1)[-1])


def _phase(raw: str | None) -> str | None:
    """``L1`` for ``L1`` and ``L1-N``; None for anything else (N, L1-L2)."""
    if raw is None:
        return None
    p = raw.split("-", 1)
    if p[0] in ("L1", "L2", "L3") and (len(p) == 1 or p[1] == "N"):
        return p[0]
    return None


@dataclass
class ConnectorState:
    """What is known about one connector of a charge point."""

    status: str | None = None
    error_code: str | None = None
    #: Measured power (W) of the last MeterValues, when the box sent it.
    power_w: float | None = None
    energy_kwh: float | None = None
    current_a: dict[str, float] = field(default_factory=dict)
    voltage_v: dict[str, float] = field(default_factory=dict)
    transaction_id: int | None = None
    id_tag: str | None = None
    # Set by the device: the limit of the profile sent last (A) and when.
    limit_a: float | None = None
    profile_sent_at: float | None = None
    remote_start_at: float | None = None
    #: Held while a device sends to this connector (one request at a time).
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    @property
    def plugged(self) -> bool:
        return self.status in PLUGGED_STATUSES

    def power(self, default_voltage_v: float) -> float | None:
        """Measured power, or else the current × voltage summed over the phases."""
        if self.power_w is not None:
            return self.power_w
        if not self.current_a:
            return None
        return sum(a * self.voltage_v.get(ph, default_voltage_v)
                   for ph, a in self.current_a.items())

    def apply_meter_values(self, meter_value: Iterable[dict[str, Any]]) -> None:
        """Take the readings of a MeterValues message (snake_case keys)."""
        total_w: float | None = None
        phase_w: dict[str, float] = {}
        currents: dict[str, float] = {}
        voltages: dict[str, float] = {}
        for mv in meter_value:
            for sv in mv.get("sampled_value") or []:
                if sv.get("format") == "SignedData":
                    continue
                try:
                    value = float(sv["value"])
                except (KeyError, TypeError, ValueError):
                    continue
                measurand = sv.get("measurand") or "Energy.Active.Import.Register"
                unit = sv.get("unit")
                raw_phase = sv.get("phase")
                phase = _phase(raw_phase)
                if measurand == "Power.Active.Import":
                    w = value * 1000.0 if unit == "kW" else value
                    if raw_phase is None:
                        total_w = w
                    elif phase is not None:
                        phase_w[phase] = w
                elif measurand == "Energy.Active.Import.Register" and raw_phase is None:
                    self.energy_kwh = value if unit == "kWh" else value / 1000.0
                elif measurand == "Current.Import":
                    currents[phase or "L1"] = value
                elif measurand == "Voltage" and phase is not None:
                    voltages[phase] = value
        if total_w is not None:
            self.power_w = total_w
        elif phase_w:
            self.power_w = sum(phase_w.values())
        elif currents:
            self.power_w = None  # from the currents (``power``)
        if currents:
            self.current_a = currents
        if voltages:
            self.voltage_v = voltages


class OcppError(RuntimeError):
    """A charge point did not accept a request."""


class ChargePointSession(_ChargePoint):
    """One connected charge point."""

    def __init__(self, cp_id: str, connection: ServerConnection,
                 central: OcppCentralSystem) -> None:
        super().__init__(cp_id, connection, response_timeout=30)
        self._central = central
        self.connection = connection
        self.last_seen = time.monotonic()
        self._configured = False
        self.boot: dict[str, Any] = {}

    async def route_message(self, raw_msg: str | bytes) -> None:
        self.last_seen = time.monotonic()
        await super().route_message(raw_msg)
        if not self._configured:
            # In a task: a call from here would wait for its answer, which
            # only this receive loop can deliver.
            self._configured = True
            self._central.spawn(self._configure(), f"ocpp_configure_{self.id}")

    # -- from the charge point ----------------------------------------------

    @on(Action.boot_notification)
    def on_boot_notification(self, charge_point_vendor: str, charge_point_model: str,
                             **kwargs: Any) -> call_result.BootNotification:
        self.boot = {"vendor": charge_point_vendor, "model": charge_point_model, **kwargs}
        _log.info("OCPP %r: boot (%s %s, firmware %s)", self.id, charge_point_vendor,
                  charge_point_model, kwargs.get("firmware_version", "?"))
        return call_result.BootNotification(
            current_time=_now_iso(), interval=HEARTBEAT_S, status=RegistrationStatus.accepted)

    @on(Action.heartbeat)
    def on_heartbeat(self) -> call_result.Heartbeat:
        return call_result.Heartbeat(current_time=_now_iso())

    @on(Action.status_notification)
    def on_status_notification(self, connector_id: int, error_code: str, status: str,
                               **kwargs: Any) -> call_result.StatusNotification:
        st = self._central.connector(self.id, connector_id)
        if st.status != status:
            _log.info("OCPP %r connector %d: %s → %s%s", self.id, connector_id, st.status,
                      status, "" if error_code == "NoError" else f" ({error_code})")
        st.status, st.error_code = status, error_code
        if status == "Available":
            st.transaction_id = st.id_tag = None
        return call_result.StatusNotification()

    @on(Action.meter_values)
    def on_meter_values(self, connector_id: int, meter_value: list[dict[str, Any]],
                        **kwargs: Any) -> call_result.MeterValues:
        self._central.connector(self.id, connector_id).apply_meter_values(meter_value)
        return call_result.MeterValues()

    @on(Action.authorize)
    def on_authorize(self, id_tag: str) -> call_result.Authorize:
        return call_result.Authorize(id_tag_info=IdTagInfo(
            status=self._central.authorize(self.id, id_tag)))

    @on(Action.start_transaction)
    def on_start_transaction(self, connector_id: int, id_tag: str, meter_start: int,
                             timestamp: str, **kwargs: Any) -> call_result.StartTransaction:
        status = self._central.authorize(self.id, id_tag)
        tid = self._central.next_transaction_id()
        if status == AuthorizationStatus.accepted:
            st = self._central.connector(self.id, connector_id)
            st.transaction_id, st.id_tag = tid, id_tag
            _log.info("OCPP %r connector %d: transaction %d started (tag %s)",
                      self.id, connector_id, tid, id_tag)
        return call_result.StartTransaction(transaction_id=tid,
                                            id_tag_info=IdTagInfo(status=status))

    @on(Action.stop_transaction)
    def on_stop_transaction(self, transaction_id: int, meter_stop: int, timestamp: str,
                            **kwargs: Any) -> call_result.StopTransaction:
        for st in self._central.connectors_of(self.id):
            if st.transaction_id == transaction_id:
                st.transaction_id = st.id_tag = None
        _log.info("OCPP %r: transaction %d stopped (%s)", self.id, transaction_id,
                  kwargs.get("reason", "Local"))
        return call_result.StopTransaction()

    @on(Action.data_transfer)
    def on_data_transfer(self, vendor_id: str, **kwargs: Any) -> call_result.DataTransfer:
        return call_result.DataTransfer(status=DataTransferStatus.unknown_vendor_id)

    @on(Action.firmware_status_notification)
    def on_firmware_status(self, **kwargs: Any) -> call_result.FirmwareStatusNotification:
        return call_result.FirmwareStatusNotification()

    @on(Action.diagnostics_status_notification)
    def on_diagnostics_status(self, **kwargs: Any) -> call_result.DiagnosticsStatusNotification:
        return call_result.DiagnosticsStatusNotification()

    # -- to the charge point ------------------------------------------------

    async def request(self, payload: Any) -> Any:
        """Send *payload*; raises on a CALLERROR or a timeout."""
        return await self.call(payload, suppress=False)

    async def _configure(self) -> None:
        settings = [("MeterValueSampleInterval", str(SAMPLE_INTERVAL_S)),
                    ("MeterValuesSampledData", MEASURANDS)]
        for key, value in settings:
            status = await self._try(call.ChangeConfiguration(key=key, value=value))
            if status == "Rejected" and value == MEASURANDS:
                status = await self._try(call.ChangeConfiguration(key=key,
                                                                  value=MEASURANDS_BASIC))
            if status not in ("Accepted", "RebootRequired"):
                _log.info("OCPP %r: %s not changed (%s); the box keeps its own setting",
                          self.id, key, status)
        await self._try(call.TriggerMessage(requested_message=MessageTrigger.status_notification))

    async def _try(self, payload: Any) -> str | None:
        try:
            result = await self.request(payload)
        except ConnectionClosed:
            return None
        except Exception as exc:  # noqa: BLE001 — the box may not support it
            _log.info("OCPP %r: %s failed: %s", self.id, type(payload).__name__, exc)
            return None
        return str(getattr(result, "status", "")) or None

    async def set_current_limit(self, connector_id: int, limit_a: float, phases: int,
                                valid_for: timedelta) -> None:
        """Send our TxDefaultProfile with *limit_a*, valid for *valid_for*."""
        now = datetime.now(UTC)
        profile = ChargingProfile(
            charging_profile_id=profile_id(connector_id),
            stack_level=PROFILE_STACK_LEVEL,
            charging_profile_purpose=ChargingProfilePurposeType.tx_default_profile,
            charging_profile_kind=ChargingProfileKindType.absolute,
            # A minute back: the box's clock may be a little behind ours.
            charging_schedule=ChargingSchedule(
                charging_rate_unit=ChargingRateUnitType.amps,
                charging_schedule_period=[ChargingSchedulePeriod(
                    start_period=0, limit=limit_a, number_phases=phases)],
                start_schedule=_now_iso(now - timedelta(minutes=1)),
            ),
            valid_to=_now_iso(now + valid_for),
        )
        result = await self.request(call.SetChargingProfile(
            connector_id=connector_id, cs_charging_profiles=profile))
        if result.status != "Accepted":
            raise OcppError(f"charge point {self.id!r} rejected the charging profile "
                            f"({result.status})")

    async def clear_current_limit(self, connector_id: int) -> None:
        """Remove our profile; the box goes back to its own behaviour."""
        result = await self.request(call.ClearChargingProfile(id=profile_id(connector_id)))
        if result.status not in ("Accepted", "Unknown"):  # Unknown: there was none
            raise OcppError(f"charge point {self.id!r} did not clear the charging profile "
                            f"({result.status})")

    async def remote_start(self, connector_id: int, id_tag: str) -> bool:
        result = await self.request(call.RemoteStartTransaction(
            id_tag=id_tag, connector_id=connector_id))
        return result.status == "Accepted"


class OcppCentralSystem:
    """The WebSocket server and the state of every connected charge point.

    Started lazily by ``ensure_started()`` (device factories are not async);
    when the port cannot be opened it tries again every ``_RETRY_BIND_S``.
    """

    def __init__(self, cfg: OcppConfig) -> None:
        self.host = cfg.host
        self.port = cfg.port
        self.allowed_tags: list[str] = []
        self.password: str | None = None
        self.update(cfg)
        self._task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._sessions: dict[str, ChargePointSession] = {}
        self._connectors: dict[tuple[str, int], ConnectorState] = {}
        #: Charge point id → id tags of the devices that use it.
        self._claimed: dict[str, set[str]] = {}
        self._tx_ids = itertools.count(int(time.time()) % 2_000_000_000)
        self.listening = asyncio.Event()

    def update(self, cfg: OcppConfig) -> None:
        """Take changed tags and password (host and port make another server)."""
        self.allowed_tags = list(cfg.allowed_tags)
        self.password = cfg.password or None

    def claim(self, cp_id: str, id_tag: str | None = None) -> None:
        """A device uses *cp_id* (and starts charging with *id_tag*)."""
        tags = self._claimed.setdefault(cp_id, set())
        if id_tag:
            tags.add(id_tag)

    # -- state ----------------------------------------------------------------

    def connector(self, cp_id: str, connector_id: int) -> ConnectorState:
        return self._connectors.setdefault((cp_id, connector_id), ConnectorState())

    def connectors_of(self, cp_id: str) -> list[ConnectorState]:
        return [st for (cp, _), st in self._connectors.items() if cp == cp_id]

    def session(self, cp_id: str) -> ChargePointSession | None:
        return self._sessions.get(cp_id)

    def online(self, cp_id: str) -> bool:
        s = self._sessions.get(cp_id)
        return s is not None and time.monotonic() - s.last_seen < OFFLINE_AFTER_S

    def authorize(self, cp_id: str, id_tag: str) -> AuthorizationStatus:
        if not self.allowed_tags or id_tag in self._claimed.get(cp_id, ()):
            return AuthorizationStatus.accepted
        wanted = id_tag.casefold()
        if any(t.casefold() == wanted for t in self.allowed_tags):
            return AuthorizationStatus.accepted
        _log.info("OCPP %r: tag %s is not in the allowed RFID tags, rejected", cp_id, id_tag)
        return AuthorizationStatus.invalid

    def next_transaction_id(self) -> int:
        return next(self._tx_ids)

    # -- lifecycle -------------------------------------------------------------

    def spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def ensure_started(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"ocpp_server_{self.port}")

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._tasks) if t is not None]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = None
        self._sessions.clear()

    async def _run(self) -> None:
        while True:
            try:
                async with serve(
                    self._handle, self.host, self.port,
                    subprotocols=[SUBPROTOCOL],
                    select_subprotocol=_select_subprotocol,
                    process_request=self._check_request,
                ) as server:
                    _log.info("OCPP central system listening on %s:%d", self.host, self.port)
                    self.listening.set()
                    await server.serve_forever()
            except OSError as exc:
                _log.error("OCPP central system cannot listen on %s:%d: %s (retrying in %d s)",
                           self.host, self.port, exc, _RETRY_BIND_S)
            finally:
                self.listening.clear()
            await asyncio.sleep(_RETRY_BIND_S)

    def _check_request(self, connection: ServerConnection, request: Request) -> Response | None:
        cp_id = charge_point_id_of(request.path)
        if not cp_id:
            return connection.respond(HTTPStatus.NOT_FOUND,
                                      "Add the charge point id to the URL: ws://host:port/<id>\n")
        if self.password is None:
            return None
        if _credentials_match(request.headers.get("Authorization"), cp_id, self.password):
            return None
        _log.warning("OCPP %r: connection refused, wrong or missing password", cp_id)
        response = connection.respond(HTTPStatus.UNAUTHORIZED, "Unauthorized\n")
        response.headers["WWW-Authenticate"] = 'Basic realm="nornwatt", charset="UTF-8"'
        return response

    async def _handle(self, connection: ServerConnection) -> None:
        cp_id = charge_point_id_of(connection.request.path if connection.request else "")
        if (old := self._sessions.get(cp_id)) is not None:
            _log.info("OCPP %r: connected again, closing the previous connection", cp_id)
            await old.connection.close()
        session = ChargePointSession(cp_id, connection, self)
        self._sessions[cp_id] = session
        for st in self.connectors_of(cp_id):
            # A box that was away may have lost our profile: send it again.
            st.limit_a = st.profile_sent_at = None
        _log.info("OCPP %r: connected from %s", cp_id, connection.remote_address[0])
        if cp_id not in self._claimed:
            _log.warning("OCPP %r: connected, but no device uses this charge point id. Add a "
                         "device of type 'OCPP wallbox' with charge point id %r", cp_id, cp_id)
        try:
            await session.start()
        except ConnectionClosed:
            pass
        finally:
            if self._sessions.get(cp_id) is session:
                del self._sessions[cp_id]
            _log.info("OCPP %r: disconnected", cp_id)


def _basic_auth(header: str | None) -> tuple[str, str] | None:
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        user, _, password = base64.b64decode(header[6:].strip(), validate=True) \
            .decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return user, password


def _credentials_match(header: str | None, user: str, password: str) -> bool:
    creds = _basic_auth(header)
    return creds is not None and creds[0] == user and hmac.compare_digest(
        creds[1].encode(), password.encode())


def _select_subprotocol(connection: ServerConnection,
                        subprotocols: list[Subprotocol]) -> Subprotocol | None:
    """``ocpp1.6``; a box that names no subprotocol is let in as well."""
    if not subprotocols:
        return None
    if SUBPROTOCOL in subprotocols:
        return SUBPROTOCOL
    raise NegotiationError(f"only {SUBPROTOCOL} is supported, the box offers "
                           f"{', '.join(subprotocols)}")


_systems: SharedPool[tuple[str, int], OcppCentralSystem] = SharedPool(
    stop=lambda cs: cs.stop())


def get_central_system(cfg: OcppConfig) -> OcppCentralSystem:
    """The central system for *cfg*'s address (one per host and port)."""
    cs = _systems.get((cfg.host, cfg.port), lambda: OcppCentralSystem(cfg))
    cs.update(cfg)
    return cs


async def stop_central_systems() -> None:
    """Stop every central system.  The application stops them together with
    all other shared connections (``SharedPool.stop_all``); this is for code
    that runs a central system alone."""
    for cs in _systems.items():
        await cs.stop()
