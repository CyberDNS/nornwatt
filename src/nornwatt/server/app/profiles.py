"""Comparison profiles and the baseline: the uncontrolled houses of the savings accounting.

Part of ``Application`` (``server/application.py``), which is composed of the
mixins in this package; ``self`` is the application.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from ...core.baseline import BaselineInputs, taken_off
from ...core.device_model import Capability as _Capability
from ...core.device_model import (
    DeviceCategory,
    DeviceSpec,
    controlled_devices,
    device_purpose,
)
from ...core.models import StorageConstraints
from ...core.savings import (
    BASELINE_VERSION,
    PROFILE_REPAIR,
    SavingsState,
    SavingsTracker,
)
from ...core.savings.profiles import (
    BUILTIN,
    FIRST_ENTITY,
    FIRST_PROFILE,
    MAX_USER_PROFILES,
    NEEDS_PV,
    NEEDS_PV_REASON,
    USER,
    Profile,
    Resolved,
    Site,
    applicable_builtins,
    battery_timer_text,
    check_entity_id,
    check_settings,
    device_text,
    display_name,
    from_charger_params,
    options_json,
    resolve,
    same_as_user,
)
from ..savings_figures import _BATTERY_BASELINE_TEXT, _regulation_text

_log = logging.getLogger(__name__)


class ProfilesMixin:
    """Comparison profiles and the baseline: the uncontrolled houses of the savings accounting."""

    def _baseline_inputs(self) -> BaselineInputs | None:
        """The devices the household baseline is computed from
        (``core/baseline``): the meter of the default tariff with the solar
        systems and batteries behind it, else the grid connection with all
        of them; and the loads that are forecast or planned on their own."""
        default_tariff = self._cfg.default_tariff_id or ""
        zone = self._tariff_zones.get(default_tariff)
        if zone is not None and zone.meter_ids:
            meters, producers, storages = zone.meter_ids, zone.producer_ids, zone.storage_ids
            whole_site = False
        elif self._grid_meter_id:
            meters = [self._grid_meter_id]
            producers = [d.device_id for d in self._registry.by_category(DeviceCategory.PV)]
            storages = [d.device_id for d in self._registry.by_category(DeviceCategory.BATTERY)]
            whole_site = True
        else:
            return None
        loads = taken_off(
            self._cfg.devices, getattr(self, "_device_forecast_providers", {}),
            default_tariff or None, whole_site=whole_site,
            tariff_of=self._cfg.tariff_resolution().import_tariff_of,
        )
        return BaselineInputs(
            meter_ids=tuple(meters), producer_ids=tuple(producers), storage_ids=tuple(storages),
            load_ids=tuple(d for d in loads if self._registry.get(d) is not None),
        )

    def _configure_baseline(self) -> None:
        device = self._registry.get(self._baseline_id) if self._baseline_id else None
        if device is None or not hasattr(device, "configure"):
            return
        inputs = self._baseline_inputs()
        if inputs is None:
            _log.warning("Baseline %r: no meter to compute it from", self._baseline_id)
            return
        device.configure(inputs)
        importer = getattr(self, "_history_importers", {}).get(self._baseline_id)
        if importer is not None and hasattr(importer, "loads"):
            importer.loads = self._baseline_load_entities()
        _log.info(
            "Baseline %r: %s + solar %s − batteries %s − %s", self._baseline_id,
            list(inputs.meter_ids), list(inputs.producer_ids), list(inputs.storage_ids),
            list(inputs.load_ids),
        )

    def _baseline_parts(self, device_id: str) -> dict[str, list[str]] | None:
        """For the baseline device: what it is calculated from, for the UI."""
        if device_id != getattr(self, "_baseline_id", None):
            return None
        device = self._registry.get(device_id)
        inputs = getattr(device, "inputs", None)
        if inputs is None:
            return None
        return {"meters": list(inputs.meter_ids), "solar": list(inputs.producer_ids),
                "batteries": list(inputs.storage_ids), "taken_off": list(inputs.load_ids)}

    def _baseline_load_entities(self) -> dict[str, str | None]:
        """Per load the baseline does not contain: the Home Assistant entity
        with its past power (its own ``history:``, else the sensor it reads),
        for the import of the baseline's past data."""
        inputs = self._baseline_inputs()
        out: dict[str, str | None] = {}
        for load_id in inputs.load_ids if inputs else ():
            spec = self._cfg.devices.get(load_id)
            source = (spec.history or {}).get("power") if spec is not None else None
            if isinstance(source, dict):
                source = source.get("entity")
            out[load_id] = (source if isinstance(source, str) and source
                            else spec.bound_entity(_Capability.POWER_W) if spec is not None else None)
        return out

    def _device_relations(self, spec: DeviceSpec | None) -> dict[str, Any]:
        """What a device is for and how it hangs together with others, for
        the UI: ``purpose`` groups the devices; ``controlled_by`` / ``controls``
        say which switch executes which device's plan (shown as one device)."""
        if spec is None:
            return {"purpose": None, "controlled_by": None, "controls": []}
        specs = self._cfg.devices
        return {
            "purpose": device_purpose(spec, specs).value,
            "controlled_by": spec.controlled_by if spec.controlled_by in specs else None,
            "controls": controlled_devices(spec.id, specs),
        }

    # -- comparison profiles (core/savings/profiles) -------------------------

    def _profile_site(self) -> Site:
        """The devices comparison profiles are resolved against.

        Raises RuntimeError while a start-up has not found the PV yet: an
        unknown PV must not read as "this installation has no PV" (it would
        drop the levels that need PV and give the house without PV a PV)."""
        if self.__dict__.get("_profile_devices_known") is False:
            raise RuntimeError("comparison profiles resolved before the devices are known")
        specs = getattr(getattr(self, "_cfg", None), "devices", {}) or {}
        thresholds = getattr(self, "_threshold_constraints", []) or []
        chargers = getattr(getattr(self, "_fleet", None), "chargers", {}) or {}
        labels = {i: spec.display_name for i, spec in specs.items()}
        labels.update({tc.device_id: tc.label or tc.device_id for tc in thresholds})
        return Site(
            pv=getattr(self, "_pv_device_id", None),
            batteries=[sc.device_id for sc in getattr(self, "_storage_constraints", []) or []],
            chargers={cid: float(spec.params.get("min_power_kw", 1.38))
                      for cid, spec in chargers.items()},
            devices=[tc.device_id for tc in thresholds],
            labels=labels,
        )

    def _trackers(self) -> dict[int, SavingsTracker]:
        """The tracker of every comparison profile recorded."""
        return self.__dict__.get("_profile_trackers") or {FIRST_PROFILE: self._savings}

    def _planned_of(self, pid: int) -> dict[str, Any] | None:
        """The active plan's planned saving in profile *pid*."""
        return (self.__dict__.get("_planned_savings") or {}).get(pid)

    def _profile(self, pid: int) -> Profile | None:
        """Stored profile *pid*; user profile 1 as the chargers' settings
        make it while none is stored yet."""
        profile = (self.__dict__.get("_profiles") or {}).get(pid)
        if profile is None and pid == FIRST_PROFILE and not self.__dict__.get("_profiles"):
            fleet = getattr(self, "_fleet", None)
            chargers = getattr(fleet, "chargers", {}) or {}
            profile = Profile(
                FIRST_PROFILE, "Without Nornwatt", USER, FIRST_ENTITY, datetime.now(UTC),
                settings=from_charger_params(
                    self._profile_site(), {cid: spec.params for cid, spec in chargers.items()}))
        return profile

    def _resolved(self, pid: int) -> Resolved:
        profile = self._profile(pid)
        if profile is None:
            raise KeyError(pid)
        return resolve(profile, self._profile_site())

    def _primary_profile(self) -> int:
        """The profile shown and asked for by default: the first user
        profile, else the first profile."""
        profiles = self.__dict__.get("_profiles") or {}
        users = [pid for pid, p in profiles.items() if p.kind == USER]
        if users:
            return min(users)
        return next(iter(profiles), FIRST_PROFILE)

    def _inputs_profile(self) -> int:
        """The profile whose slots carry what every profile shares (the
        import price as booked, the energy): the default one, unless it is
        still being filled while another one is complete."""
        primary = self._primary_profile()
        trackers = self.__dict__.get("_profile_trackers") or {}
        if primary in trackers and trackers[primary].state.baseline < BASELINE_VERSION:
            ready = [pid for pid, t in trackers.items() if t.state.baseline >= BASELINE_VERSION]
            if ready:
                return ready[0]
        return primary

    def _profile_id(self, profile: int | None) -> int:
        """*profile* as asked for by the API (None: the default one)."""
        if profile is None:
            return self._primary_profile()
        if profile not in self._trackers():
            raise HTTPException(status_code=404, detail=f"no comparison profile {profile}")
        return profile

    def _tracker_of(self, pid: int) -> SavingsTracker:
        return self._trackers().get(pid) or self._savings

    def _new_tracker(
        self, profile: Profile, state: SavingsState | None,
        batteries: Sequence[StorageConstraints] | None = None, step: int | None = None,
    ) -> SavingsTracker:
        """The accounting of *profile*'s uncontrolled house."""
        resolved = resolve(profile, self._profile_site())
        current = getattr(self, "_savings", None)
        tracker = SavingsTracker(
            batteries if batteries is not None
            else current.batteries if current is not None else self._storage_constraints,
            step_minutes=step or (current._step_minutes if current is not None
                                  else self._optimizer.step_minutes),
            state=state,
            devices=self._threshold_constraints,
            power_charges=self._power_charges,
            chargers=resolved.chargers,
            house=resolved.house,
        )
        if current is not None:
            for device_id, (model, ambient) in current._thermal.items():
                tracker.set_thermal_model(device_id, model, ambient)
        return tracker

    async def _setup_profiles(self) -> None:
        """Load the comparison profiles and build a tracker for each.

        On the first start with profiles, the uncontrolled house of before
        (the chargers' ``baseline`` / ``baseline_start`` settings, which are
        read only here) becomes user profile 1 with everything recorded for
        it.  The built-ins that apply to the devices and are missing are
        added; one that no longer applies is kept but not recorded."""
        site = self._profile_site()
        rows = await self._storage.load_savings_profiles()
        now = datetime.now(UTC)
        if not rows:
            first = await self._storage.query_savings_slots(
                datetime.min.replace(tzinfo=UTC), now, limit=1)
            settings = from_charger_params(
                site, {cid: spec.params for cid, spec in self._fleet.chargers.items()})
            await self._storage.add_savings_profile(
                "Without Nornwatt", USER, FIRST_ENTITY, settings,
                first[0]["slot_start"] if first else now, profile_id=FIRST_PROFILE)
            _log.info("Savings: the uncontrolled house of the device settings is now user "
                      "profile 1 (%s)", ", ".join(
                          f"{cid}: {c['baseline']}" for cid, c in settings["chargers"].items()) or "-")
        have = {r["key"] for r in rows if r["kind"] == BUILTIN}
        applicable = applicable_builtins(site)
        for spec in applicable:
            if spec.key not in have:
                await self._storage.add_savings_profile(
                    display_name(spec, site), BUILTIN, spec.entity_id, {}, now, key=spec.key)
                _log.info("Savings: built-in comparison profile %r added", display_name(spec, site))
        rows = await self._storage.load_savings_profiles()
        order = {spec.key: i for i, spec in enumerate(applicable)}
        specs = {spec.key: spec for spec in applicable}
        # The name comes from the code by key, so a rename reaches stored rows too.
        builtins = sorted((Profile(**{**r, "name": display_name(specs[r["key"]], site)})
                           for r in rows if r["kind"] == BUILTIN and r["key"] in order),
                          key=lambda p: order[p.key or ""])
        for r in rows:
            if r["kind"] == BUILTIN and r["key"] not in order:
                _log.warning(
                    "Savings: built-in comparison profile %r (id %d) is stored but not recorded: "
                    "on these devices it is the same house as a level before it",
                    r["name"], r["id"])
        users = [Profile(**r) for r in rows if r["kind"] == USER]
        self._profiles = {p.id: p for p in [*users, *builtins]}
        self._profile_trackers = {}
        self._savings = None  # type: ignore[assignment]
        repair = []
        for profile in self._profiles.values():
            state = await self._load_savings_state(profile.id)
            tracker = self._new_tracker(profile, state)
            if tracker.state.repaired < PROFILE_REPAIR:
                # Recomputed once from the history, with the next ticks (a
                # tracker without a state is filled from it anyway).
                tracker.state.baseline = 0
                tracker.state.repaired = PROFILE_REPAIR
                if state is not None:
                    repair.append(profile.name)
            self._profile_trackers[profile.id] = tracker
        if repair:
            _log.info("Savings: the recorded slots of %s are recomputed once from the history",
                      ", ".join(repr(n) for n in repair))
        self._savings = self._profile_trackers[self._primary_profile()]
        self._check_profile_houses()

    def _check_profile_houses(self) -> None:
        """Log a warning for every profile whose tracker runs another house
        than the one the listing resolves for it."""
        site = self._profile_site()
        for pid, tracker in self._trackers().items():
            profile = self._profile(pid)
            if profile is None:
                continue
            resolved = resolve(profile, site)
            if tracker.house != resolved.house or tracker.chargers != resolved.chargers:
                _log.warning(
                    "Savings: comparison profile %r is recorded with another house than it "
                    "is listed with (recorded: %s, %s; listed: %s, %s)",
                    profile.name, tracker.house, tracker.chargers,
                    resolved.house, resolved.chargers)

    async def _since(self, pid: int) -> datetime | None:
        """Start of the first slot recorded for profile *pid*."""
        first = await self._storage.query_savings_slots(
            datetime.min.replace(tzinfo=UTC), datetime.now(UTC), profile=pid, limit=1)
        return first[0]["slot_start"] if first else None

    async def _profiles_json(self) -> dict[str, Any]:
        """Every comparison profile with what each device does in it and
        since when it has data (``/api/savings/profiles``)."""
        site = self._profile_site()
        # A built-in that is the same house as a user profile is recorded
        # but not listed: it would show the same figures twice.
        duplicates = same_as_user(self._profiles.values(), site)
        out = []
        for pid, profile in self._profiles.items():
            if pid in duplicates:
                continue
            resolved = resolve(profile, site)
            since = await self._since(pid)
            out.append({
                "id": pid, "name": profile.name, "kind": profile.kind,
                "key": profile.key, "entity_id": profile.entity_id,
                "entities": self._profile_entities(profile.entity_id),
                "created_at": profile.created_at.isoformat(),
                "since": since.isoformat() if since else None,
                "pending": self._tracker_of(pid).state.baseline < BASELINE_VERSION,
                "devices": [{**d, "text": self._device_profile_text(d)} for d in resolved.devices],
                "settings": profile.settings,
            })
        return {
            "default": self._primary_profile(),
            "max_user_profiles": MAX_USER_PROFILES,
            "profiles": out,
            # What a new user profile can choose per device: the option
            # fields of its kind (the config UI's specs), the default values,
            # and the choices that need PV.
            "devices": [
                {"device_id": d["device_id"], "kind": d["kind"], "label": d["label"],
                 "fields": options_json(d["kind"]), "default": d["options"],
                 **({"needs_pv": {"choices": sorted(NEEDS_PV), "reason": NEEDS_PV_REASON}}
                    if d["kind"] == "charger" else {})}
                for d in resolve(Profile(0, "", USER, "", datetime.now(UTC)), site).devices
            ],
        }

    @staticmethod
    def _profile_entities(entity_id: str) -> list[dict[str, str | None]]:
        """The Home Assistant entities a profile publishes."""
        from ...mqtt.savings_entities import savings_entities
        return savings_entities(entity_id)

    def _device_profile_text(self, entry: Mapping[str, Any]) -> str:
        """What a device does in a profile, for the page: a present battery
        with its meter and what it leaves there."""
        if entry["kind"] == "battery" and entry["setting"] != "absent":
            sc = next((x for x in self._storage_constraints if x.device_id == entry["device_id"]), None)
            if sc is not None:
                text = (_BATTERY_BASELINE_TEXT.get(sc.own_meter, _BATTERY_BASELINE_TEXT["zone"])
                        + _regulation_text(self._regulation_of(sc)) + battery_timer_text(entry))
                return text + (" (added after the profile was made: its default)"
                               if entry.get("added") else "")
        return device_text(entry)

    async def create_profile(self, name: Any, entity_id: Any, settings: Any) -> dict[str, Any]:
        """Save a new user profile; it is recorded from now on and filled
        from the history still there with the next control tick.  Raises
        ValueError with what is wrong."""
        name = str(name or "").strip()
        problems: list[str] = []
        if not name or len(name) > 60:
            problems.append("name: 1 to 60 characters")
        users = [p for p in self._profiles.values() if p.kind == USER]
        if len(users) >= MAX_USER_PROFILES:
            problems.append(f"at most {MAX_USER_PROFILES} user profiles: delete one first")
        stored = await self._storage.load_savings_profiles()
        if (problem := check_entity_id(entity_id, [r["entity_id"] for r in stored])) is not None:
            problems.append(problem)
        clean, setting_problems = check_settings(self._profile_site(), settings)
        problems += setting_problems
        if problems:
            raise ValueError("; ".join(problems))
        now = datetime.now(UTC)
        pid = await self._storage.add_savings_profile(name, USER, str(entity_id), clean, now)
        profile = Profile(pid, name, USER, str(entity_id), now, settings=clean)
        self._profiles[pid] = profile
        # Its state starts at baseline 0: the next tick fills it from the
        # history (``_rebuild_savings``).
        tracker = self._new_tracker(profile, None)
        tracker.state.repaired = PROFILE_REPAIR   # made after the repairs: none to do
        self._profile_trackers[pid] = tracker
        self._savings = self._profile_trackers[self._primary_profile()]
        _log.info("Savings: user profile %d %r created", pid, name)
        self._check_profile_houses()
        await self._publish_savings_profiles()
        return next(p for p in (await self._profiles_json())["profiles"] if p["id"] == pid)

    async def delete_profile(self, pid: int) -> None:
        """Delete a user profile with its slots, state and entities."""
        profile = self._profiles.get(pid)
        if profile is None:
            raise KeyError(pid)
        if profile.kind != USER:
            raise ValueError("built-in profiles cannot be deleted")
        await self._storage.delete_savings_profile(pid)
        del self._profiles[pid]
        self._profile_trackers.pop(pid, None)
        self._planned_savings.pop(pid, None)
        self._savings = self._profile_trackers[self._primary_profile()]
        _log.info("Savings: user profile %d %r deleted", pid, profile.name)
        if self._mqtt_publisher is not None:
            await self._mqtt_publisher.remove_savings_profile(profile.entity_id)
        await self._publish_savings_profiles()
