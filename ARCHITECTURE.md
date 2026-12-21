# Architecture

This document describes the technical architecture of Nornwatt: the
structure, key abstractions, design decisions, and the rationale behind them.
It is intended as a reference for contributors and as a guide for incremental
implementation.

---

## Language & Runtime

- **Python 3.14+** — async-native, strong ecosystem, low barrier for contributors
- **`asyncio`** throughout — all I/O (devices, storage, event dispatch) is async
- **`pydantic` v2** — all data models use Pydantic for validation, serialization,
  and schema documentation
- **`pytest` + `pytest-asyncio`** (`asyncio_mode = "auto"`) for all tests

---

## Repository Layout

[src layout](https://packaging.python.org/en/latest/discussions/src-layout-vs-flat-layout/);
the web UI is a separate Vue project in `frontend/`, built into
`src/nornwatt/frontend/`.

```
src/nornwatt/
  core/        # The domain, no I/O of its own: models, protocols and the logic on them
    models.py, device.py, tariff.py, forecast.py, optimizer.py, registry.py
    param_spec.py         # ParamSpec: one setting, validated by the loader, drawn by the UI
    category_schemas.py   # categories, capabilities, connections, model params per category
    device_model.py       # DeviceSpec: a device entry of config.yaml, parsed and validated
    config.py, config_schema.py   # AppConfig; schemas and defaults of the sections (`setting()`)
    plugin_registry.py    # what a plugin registers; shared connection pools
    control/              # the control loop (loop.py), its types, grid limit, fail-safe,
                          #   restart hold, the batteries' cost ledger
    savings/              # savings accounting: tracker (+ holding, ev_sessions, uncontrolled,
                          #   devices), ledger, state, samples, reporting, profiles, rebuild
    ev/                   # cars: models, vehicles and sessions, journeys, driving habits,
                          #   day types, calendars, public holidays
    learning/             # the learned models: consumption, cycles, thermal, PV, price, ...
    health.py, alerts.py, self_test.py     # what can go wrong, and what then
    timeutil.py           # time helpers every layer shares
  assets/      # Control contributors: what a car (ev.py) or a threshold device does per tick
  config/      # config.yaml: load (yaml.py), removed forms (removed.py), migrate (migrate.py),
               #   edit in place (document.py, form.py, store.py)
  loader/      # AppConfig -> devices, tariffs, forecasts; checks.py is the one place that
               #   says whether a configuration is valid
  plugins/     # Device, tariff and forecast integrations, and the MILP optimizer
    _homeassistant/       # client, bindings, actuators, modes (ModeTable), device bases
    _modbus/, _ocpp/      # shared transports (not plugins themselves)
    homeassistant_*/, modbus/, tasmota/, zendure/, openwb_*/, ocpp/, tibber*/, ...
    learned/              # the learned forecast and the learners (store.py: ModelStore,
                          #   refit.py: RefitSchedule, learners.py: build_learners)
    learned_pv/, learned_price/
    milp_highs/           # the optimizer: optimizer.py (prepare, solve, plan), model.py
                          #   (ModelBuilder, one method per part of the model), solve.py,
                          #   extract.py, ev_terms.py, threshold_terms.py, slots.py, explain.py
  mqtt/        # Home Assistant entities over MQTT discovery (publisher + one module per entity group)
  storage/
    sqlite/    # the database: schema.py (tables, MIGRATIONS), backend.py, one store per
               #   kind of data, reader.py (read-only access for tools)
  server/      # The running application and its HTTP API (see "The application" below)
  replay/      # `nornwatt replay`: make past plans again from stored inputs
  support/     # support bundles (anonymise, encrypt), the log buffer
  backup.py    # export / import of an installation
tests/         # tests/nornwatt (unit and API), tests/e2e (browser, with --slow)
```

Plugins ship with the package and are listed once in `plugins/__init__.py`
(`register(registry)` per plugin); only those a configuration names are
built. A device plugin says where its readings come from (`source`:
`homeassistant`, `native`, `virtual`, `derived`), so no code outside a plugin
matches on plugin names. A factory that cannot build because something it
needs is not configured raises `PluginUnavailable`; a mistake in the
configuration is a `DeviceConfigError`.

A setting's default is written once, in its `ParamSpec`: the loader validates
against it, the UI shows it, and the code reads the value with
`spec_value(SETTINGS, cfg, "key")` (sections: `config_schema.setting`).
What a plugin can only tell by looking at an entry as a whole (a mode table
without the mode it releases to, a control without the entity it needs) it
reports through `register_device(check=…)`; validation calls it, so a save
finds the same mistakes a build would.

**Dependencies point inwards.** `core` imports nothing from the other
packages at runtime (`plugin_registry.py` names plugin types for type
checking only). `assets`, `config`, `loader`, `storage`, `mqtt` and `plugins` build
on `core`; no plugin imports `server`. `server` wires everything together.

---

## Core Abstractions

### Typing approach: `Protocol` over `ABC`

The interfaces plugins implement (`Device`, `TariffModel`, `ForecastProvider`,
`Optimizer`, `ControlContributor`) are `typing.Protocol`s. Plugins do not
inherit from a base class; they only need to match the interface. Optional
abilities of a device (`release`, `refit`, `diagnostics`, …) are looked up on
the object where they are used.

### Device

A `Device` represents any physical or virtual component that produces,
consumes, or stores energy.

```python
class Device(Protocol):
    @property
    def device_id(self) -> str: ...

    @property
    def category(self) -> DeviceCategory: ...

    async def get_state(self) -> DeviceState: ...

    async def send_command(self, command: DeviceCommand) -> None: ...
```

`DeviceCategory` (`core/category_schemas.py`) says what a device is:
`METER`, `PV`, `BATTERY`, `CHARGER`, `THERMAL_LOAD`, `SWITCH`, `CONSUMER`,
`VEHICLE`, `SENSOR`.  It comes from the `category:` of the device's config
entry (`DeviceSpec`); see DOMAIN_MODEL.md for the category schemas.

`DeviceState` is a Pydantic model holding normalized readings (power,
SoC, availability, etc.) with a timestamp.

### How the parts talk

There is no message bus: the application calls storage, tariffs, forecasts,
the optimizer and the control loop through their interfaces. The polling
loop writes each reading to the registry and the database; the planning loop
hands every new plan to the control loop (`ControlLoop.update_plan`), which
follows it from its next tick.

### ForecastProvider

Supplies predictions for a scalar quantity over a planning horizon.

```python
class ForecastProvider(Protocol):
    @property
    def quantity(self) -> ForecastQuantity: ...  # PRICE, PV_GENERATION, CONSUMPTION

    async def get_forecast(self, horizon: timedelta) -> list[ForecastPoint]: ...
```

Multiple providers for the same quantity can coexist; the optimizer selects
or blends them.

### TariffModel

Describes the pricing structure of the grid connection.

```python
class TariffModel(Protocol):
    async def price_at(self, dt: datetime) -> float: ...           # €/kWh
    async def price_schedule(self, horizon: timedelta) -> list[TariffPoint]: ...
```

Implementations can be static (flat rate, ToU schedule) or dynamic
(live feed from Tibber, aWATTar, etc.).

### Optimizer

Receives current system state and forecasts; returns an `EnergyPlan`.

```python
class Optimizer(Protocol):
    async def optimize(self, context: OptimizationContext) -> EnergyPlan: ...
```

`OptimizationContext` contains the current `DeviceState` for all registered
devices, the energy topology (for cost attribution), available forecasts,
all active tariff models, and all active asset constraints discovered at
runtime.

`EnergyPlan` is a time-indexed schedule of control actions (Pydantic model).

The plan covers `context.horizon` in steps of `step_minutes`. `context.outlook`
is the time after it that the optimizer plans along in coarse steps, on
estimated prices and the forecasts that reach that far, so that a deadline or
an expensive day after the horizon shapes the plan. The outlook's flows are
returned as `EnergyPlan.outlook`; they carry no intents and are not followed.

### The application

`server.Application` is the one object that owns the runtime: the registry,
tariffs, forecasts, optimizer, control loop, savings trackers, storage and
the three loops (polling, planning, control). It is composed of one mixin per
concern, so each concern has its own module:

| Module | Concern |
|---|---|
| `server/application.py` | Construction, start / stop, reload, "configuration needed", building the API |
| `server/app/runtime.py` | Building everything from the configuration |
| `server/app/history.py` | Polling loop, retention, history imports |
| `server/app/planning.py` | Planning loop: optimizer inputs, the plan run, the forecast archive |
| `server/app/control.py` | Control tick: live situation, setpoints, power charges, execution log |
| `server/app/control_modes.py` | Releasing devices, restart hold, observe / active |
| `server/app/ev_plans.py`, `ev_sessions.py` | Charge plans, journeys, day types; sessions, habits, charging goals |
| `server/app/savings.py`, `savings_views.py`, `savings_rebuild.py`, `profiles.py` | Savings: tracking, the figures shown, rebuilding from history, comparison profiles |
| `server/app/tariff_zones.py`, `prices.py` | Tariff zones and energy flows; price schedules for the planner |
| `server/plan_inputs.py`, `savings_figures.py` | Pure functions the parts above use |

The mixins share the application's state (`self`); they are a split by
concern, not independent services. A part reads another part's state through
`self`, so a new attribute is set in `Application.__init__` or
`_build_runtime`, where all of them are listed.

The HTTP API is one `mount_*_api(api, app)` function per topic
(`server/status_api.py`, `plan_api.py`, `savings_api.py`, `history_api.py`,
`vehicles_api.py`, `config_api.py`, `calendars.py`, `backup_api.py`,
`support_api.py`, `self_test_api.py`), mounted by `Application._build_api`
in that order; the static frontend is mounted last.

---

## Configuration

### One file: `config.yaml`

Devices and the energy model are declared in `config.yaml`, which is the
single source of truth — whether it is edited by hand or from the web UI.
See [`DOMAIN_MODEL.md`](DOMAIN_MODEL.md) for the full reference and
[`config.yaml.example`](config.yaml.example) for a complete annotated example.

The main top-level sections are: `backends`, `tariffs`, `devices` (with
`metered_by` connections forming the metering tree), and `optimizer`.

### Editing from the UI

**Settings** covers the whole file and `secrets.yaml`, one page per topic
(`frontend/src/settings.ts`). Every form is
generated from the schemas the loader validates against, so the UI offers
exactly what the loader accepts:

| Part of the file | Schema |
|---|---|
| devices: capabilities, params, allowed connections | `CATEGORY_SCHEMAS` (`core/category_schemas.py`) |
| devices: plugin settings, bindable capabilities, binding keys | each plugin's `register_device(..., settings=…, binding=…)` |
| `tariffs:`, `forecasts:`, a device's `forecast:` | each plugin's `register_tariff` / `register_forecast(..., settings=…)` |
| `backends`, `optimizer`, `controller`, `server`, `logging`, `energy_dashboard`, `alerts` | `SECTION_SCHEMAS` (`core/config_schema.py`) |
| a device's `learning:` options | `LEARNING_OPTIONS` (`plugins/learned`), `THERMAL_LEARNING` (`core/config_schema.py`) |

All of them are built from `ParamSpec`: a kind (`float`, `int`, `bool`, `str`,
`list`, `dict`), limits and choices, and for structured values `items` (list
items), `fields` (a mapping with fixed keys) or `values` (a mapping with free
keys). Flags say what a value refers to (`ref` a device, `tariff`, `entity`,
`secret`, `plugin`), when it applies (`when`: only while sibling settings have
given values, which also limits `required`) and how the UI treats it
(`label`, `default`, `advanced`, `legacy`, `restart`). Plugins, categories and
capabilities have a `title`; a setting without a `label` gets one derived from
its key (`max_charge_kw` → "Max charge (kW)"). `loader/config_validation.py`
checks the sections and collections; `validate_plugins` checks the devices.

**Frontend components** (`frontend/src/config/`). The editors are reusable and
schema-driven; a form is a `SchemaForm` over a `{key: spec}` mapping.

| Component | Edits |
|---|---|
| `fields/FieldInput`, `fields/editors.ts` | picks the editor for a spec (`editorFor`) |
| `fields/SchemaField`, `fields/SchemaForm` | a labelled field; a grid of fields for a mapping |
| `fields/ScalarInput`, `OptionSelect`, `EntityPicker` | single values, dropdowns, HA entities |
| `fields/SecretPicker` | a reference to a secret, with creating / replacing it in place |
| `fields/ListEditor`, `TableEditor`, `MapEditor` | lists, lists of records, free mappings |
| `fields/PluginEditor` | `type` + that plugin's settings (tariff, forecast, fallback) |
| `fields/LearningEditor`, `LoadProfileEditor`, `JsonEditor` | `learning:`, static profiles, raw fallback |
| `FormShell` + `useConfigForm` | the frame of a form: live validation, save, remove |
| `DeviceForm`, `CollectionPanel`, `SectionForm`, `SecretsPanel` | the pages, composed from the above |

A new kind of value needs one editor component and one line in `editorFor` (`fields/editors.ts`); a
new setting only needs its `ParamSpec`.

A save (`PUT /api/config/…`, `server/config_api.py`) goes through these steps:

1. `config/document.py` (through `config/store.py`) applies the change to the file text in memory. Only the
   lines of that entry or section are rewritten, in the list style the file
   already uses; comments, `!secret` tags and all other lines stay byte for
   byte. The result is parsed again and must hold exactly what was asked for.
2. The new text is checked exactly as a start with it would be. Problems are
   returned as a list and nothing is written.
3. The file is written atomically; the previous version is kept in
   `config_backups/` next to it (the newest 20).
4. `Application.reload_config()` applies it without a restart.

**Secrets** never reach the UI. A `!secret name` value is exchanged as its
name; a plain value of a setting declared `secret` is exchanged as a
placeholder that means "keep what is in the file". `SecretsStore` sets and
removes entries of `secrets.yaml` (write-only values, mode 600); a secret
that is in use cannot be removed, and replacing one applies the
configuration again.

### Reload without a restart

`reload_config()` validates the file first (an invalid file changes nothing),
then stops the polling, planning and control loops, rebuilds everything that
is built from the configuration (`_build_runtime`: devices, tariffs,
forecasts, fleet, control loop, learners, MQTT publisher) and starts the
loops again. The API server and the database stay up; connections that the
new configuration still uses (Home Assistant client, Modbus, MQTT bridges,
Tibber) are kept, the others are closed. Stored data is keyed by device id
and is picked up again. It is the same sequence as a restart, so it has the
same effects: no control ticks for a few seconds, a fresh plan right after,
and in-memory control state (e.g. minimum run times) starts over.

`POST /api/config/reload` does the same for a file edited by hand; a notice
on every page offers it when the file on disk differs from what is running
(`GET /api/config/state`).
`server.port`, `server.api_token` and `server.trusted_hosts` still need a
restart.

### Observe mode: switching control without a reload

`control: observe | active` (`DeviceSpec.control`, only for the categories
the control loop commands: battery, charger, thermal load) is the one
setting applied without a reload: `PUT /api/config/devices/{id}/control`
writes it into the entry (config store, as every edit) and calls
`Application.set_device_control`, which updates the running spec and the
set of observed devices (`_observed`) and adopts the new file text as the
running one.  `ControlLoop.tick(observed=…)` computes setpoints for every
contributor but sends none to observed devices; the charger side effects
(vehicle assignment, SoC push, refresh) are skipped for them too, and
`_release_devices` leaves them (and the switch of an observed thermal load)
alone.  Switching to observe releases the device once.  The projected
savings (`core/savings/projection.py`) run a second `SavingsTracker` on samples in
which the observed devices follow the would-send setpoints; its slots are
stored in `projected_savings_slots`.  New devices get `control: observe` from
the config API (`create`); an entry without it is active, so existing
configurations are unchanged.

### Alerts: health checks, hysteresis and channels

Problems that need the user's attention are found in one place and reported
through every channel from there (#67):

| Part | Role |
|---|---|
| `core/health.py` | The checks, pure: `HealthChecks.run(HealthSnapshot)` returns a `Finding` per problem seen right now, each with its severity and delays. `catalog()` lists every alert that can be raised with a configuration |
| `core/alerts.py` | `AlertRegistry`: a finding becomes an alert after its `raise_after_s`, is cleared after being absent for `clear_after_s`, escalates after `escalate_after_s`. Stable keys (`device_unavailable.<device>`) |
| `server/alerting.py` | `AlertService`, one per process (it survives reloads): builds the snapshot from the application every 30 s in its own task, applies the findings, stores changes (table `alerts`) and syncs the channels. The planning loop reports its runs to it |
| `server/alert_channels.py` | `AlertNotifier`: `persistent_notification.create` / `dismiss` with a fixed id per alert, and the optional push through a `notify` action; failed calls are retried |
| `mqtt/alert_entities.py` | A `problem` binary sensor per catalog entry and two summary sensors |

The UI computes nothing itself: the status payload carries the active alerts
(`alerts`), `GET /api/alerts` adds history, catalog and channels.  A new
check is a method of `HealthChecks` plus, when it needs new facts, a field of
the snapshot; it then reaches every channel.  A dry run keeps its alerts to
its own UI and API (no notifications, no MQTT entities).

### Configuration needed: a config mistake never stops the process

`Application.start()` never fails on the configuration. When the file has
problems (invalid YAML, schema errors, a missing secret, an unknown plugin)
or building it raises, the problems are kept in `config_problems` and the
runtime is built from `config/yaml.fallback_config()`: no devices, tariffs or
forecasts; `server`, `logging` and `backends.homeassistant` when they can be
read (the API is locked to the trusted hosts if the file names an
`api_token` it cannot read); no MQTT (the publisher would remove the
entities of the missing devices). Only the API and the history maintenance
run — no polling, planning or control — and the stored savings state is not
overwritten. `configuration_state()` (in `/api/status`, `/health`,
`/api/config/state` and `/api/config/file`) tells the UI.

In this state the config API saves a change that still leaves problems, as
long as it adds none (`PUT /api/config/text` saves any text), and applies the
file as soon as it is valid: `reload_config()` then builds the real runtime
and starts the loops. While a configuration runs, a change with problems is
refused as before.

**Home Assistant of the add-on.** When `SUPERVISOR_TOKEN` is set and no
`backends.homeassistant` is configured, the loader adds the Supervisor proxy
(`http://supervisor/core`, websocket `ws://supervisor/core/websocket`) as the
Home Assistant backend (`HomeAssistantConfig.supervisor`), so a new add-on
install needs no token.

---

## Storage

Runtime device state is **in memory**. `SqliteStorageBackend`
(`storage/sqlite/`, `aiosqlite`) is the only database and no external server
is ever required. It is composed of one store per kind of data:

| Store | Holds |
|---|---|
| `history.py` | measured power / SoC per 5 minutes and per hour, imported history |
| `ledger.py` | the battery cost ledger and its history |
| `savings.py` | savings slots, checkpoints and state per comparison profile, the profiles |
| `plans.py` | plan snapshots with their inputs, the forecast archive, the execution log |
| `ev_plans.py`, `day_types.py`, `vehicles.py` | what the user set for the cars and days; charging sessions |
| `alerts.py`, `self_tests.py` | alert history, self-test results |

`schema.py` has every table; `backend.py` creates them, adds missing columns
and runs the versioned migrations (`SCHEMA_VERSION`, `PRAGMA user_version`).

Devices, tariffs and settings are **never** stored in the database, only in
`config.yaml`. What the user sets from the UI day to day (charge plans, day
types, comparison profiles, guest mode) is stored in the database.

---

## Testing

- **`pytest` + `pytest-asyncio`** with `asyncio_mode = "auto"` in `pyproject.toml`
- Device plugins are tested with lightweight fakes that implement the
  `Device` protocol; no real hardware is required (`tests/helpers`)
- The application is tested through its API with a real `Application` on a
  temporary configuration and database
- Rules for fast tests and the tests per area: `docs/development.md`
