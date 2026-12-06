# Roadmap

Working list for Nornwatt: what exists, what is being worked on next,
and what comes later. Open items link to their GitHub issue.

## Direction

- **Native plugins where control or reliability matters:** batteries, grid
  meters, EV chargers, price sources. They run locally and need no cloud or
  bridge in the control path.
- **Home Assistant entities for everything else:** read-only consumers,
  sensors, simple switches. No extra plugin needed when HA already has the
  integration.
- **Learn from data instead of configuring profiles:** consumption and thermal
  models are fitted from HA long-term statistics and local history.
- **No ioBroker:** every source is native or comes from Home Assistant; the ioBroker plugins were removed (#112).
- **Accuracy before features:** plan quality and correct accounting (savings,
  ledger) come first, because every later feature builds on them.

---

## Done

### Core and planning
- [x] Event bus, device registry, metering topology (incl. Messkonzept 8 with differential meters)
- [x] Unified device model: `category` instead of `role`, category schemas with validation, `metered_by` instead of a separate `topology:` tree, composition step for the optimizer (#97 phase 2)
- [x] Consistency review: vehicle API (`/api/vehicles`), labels instead of ids in the UI, ledger only for batteries, legacy savings tables removed, docs and examples rebuilt (#97 phase 5, #112)
- [x] SQLite storage with retention; all timestamps stored in UTC (#62)
- [x] MILP optimizer (HiGHS) over the full horizon (up to 48 h, 15-min steps): batteries, EVs, threshold devices, secondary tariff zones
- [x] Battery ledger (cost basis of stored energy), degradation cost, standby losses, terminal value
- [x] Planning runs aligned to slot boundaries (#63)
- [x] Solver precision/time-limit knob; MIP gap and time-limit hits logged (`precision: 0.1` → 0 time-limit hits, median solve < 1 s)
- [x] Real-time control layer: follows the plan per slot, tracks slot energy for charge intents, shares PV by capability, grid connection limit (#75)
- [x] PV surplus at the household meter valued at the secondary tariff when separately billed loads would use it (#78)
- [x] Persisted plans, plan snapshots, control execution log and SoC corrections
- [x] Explicit behaviours for batteries and chargers (`charge`, `discharge`, `hold`, `absorb_surplus`, `self_consumption`, `stop`) next to the watt value; devices declare what they support (#127)
- [x] A failing device no longer aborts the control tick; the others still get their commands (#125)
- [x] Fail-safe: every controllable device has a `release()` back to its own behaviour; stale-plan and control-loop watchdogs; status in `/api/status` and a UI notice (#135, #138); tested on the live installation (2026-11-30)
- [x] Observe mode: new devices only observe ("would send" in the execution log, projected savings); control switched on per device (#134, #149)
- [x] Terminal value aware of the next day's PV refill; SoC line in the battery plan charts (#145)
- [x] Plan decisions explained per device and slot (#70, #151)
- [x] Hold reasons for batteries compared per kWh stored, standby use named (#196)
- [x] Battery self-consumption modelled in planner, savings and control, learned from the energy balance (#159); efficiency learning robust for batteries that snap to 100 % (#156)
- [x] SMA discharge reaches its setpoint despite the inverter's own draw (#157)
- [x] Fixed loss while converting in the battery model (`charge_loss_w` / `discharge_loss_w`): planner, savings, SMA commands; measured directly from battery-side power (`battery_power_w`, SMA) or learned from the energy balance; measured values in the SMA profile (#169)
- [x] SMA charge setpoints at the AC connection, commands repeated every 2 minutes (#167)
- [x] A discharge never exceeds the load and follows a load drop instead of switching off (#183)
- [x] Thermal loads: min run/off time counted in hours, the control loop's hold planned, no daily thermostat resync (#180)
- [x] API server and MCP streams shut down in order on stop (#173, #174, #175)

### Devices and sources
- [x] Tibber: prices and cloud live meter (native; device plugin `tibber_cloud`)
- [x] Tibber Pulse read locally from the bridge, SML decoding (#61)
- [x] Tasmota: meters via IR heads (main grid meter) and energy plugs, read locally (#95)
- [x] Modbus TCP, profile-driven, with SMA Sunny Boy Storage profile (native); the SMA is commanded through its battery management, released when Nornwatt stops (#123)
- [x] Zendure via cloud or local MQTT (native)
- [x] openWB via MQTT or Home Assistant; vehicle assigned to the chargepoint by Nornwatt
- [x] Home Assistant connection over one websocket with a state cache and service calls; REST only as fallback (#124)
- [x] Home Assistant device types for every category, configured through entities only (#106):
  - shared read bindings and actuators (switch, number, select) with write-on-mismatch, rate limit and read-back; `homeassistant_sensor` (#126)
  - `homeassistant_battery`: signed power number, separate charge/discharge numbers, mode + power, action, or mode control (#128)
  - `homeassistant_charger`: current, power or action control, optional phases (#129)
  - `homeassistant_thermostat`: climate and water heater by target temperature, HVAC mode or preset, with safety fallback (#130)
  - presets in the config UI (openWB, go-e, Wallbox, Huawei LUNA2000, SolarEdge, thermostats, hot-water tank) and an HA entity selector (#131)
- [x] Consumers imported automatically from the HA Energy dashboard ("individual devices"), incl. nesting (#93)
- [x] Forecast.Solar PV forecast (native)
- [x] Flat-rate and static-profile tariffs/forecasts
- [x] Time-of-use tariff (day/night, weekday, season), composable on top of another tariff (`base:`), with a UI editor (#104, #146)
- [x] Power-dependent charges: power threshold (Luxembourg) and monthly peak (Flanders), in planning and savings (#105, #148)
- [x] A later month in the plan starts from this month's peak (#192)
- [x] ENTSO-E day-ahead tariff for every EU price zone, with fees, taxes and markup (#103, #150); unknown prices estimated from the latest local day
- [x] ENTSO-E reads only the SDAC day-ahead series (#207)
- [x] Past data imported from Home Assistant into the hourly history, one entity per direction (#161)
- [x] ioBroker-based plugins removed; a config using one fails at startup and names the replacement (#112)

### Vehicles, loads and learning
- [x] Vehicles as devices with their own HA data (SoC, range, plugged, location), independent of the charger (#97 phase 3)
- [x] Charging sessions: default vehicle per charger, reassignment in the UI/MQTT, guest car (PV only or charge now)
- [x] SoC estimated between car reports from charger energy × charge curve; optional SoC push to openWB
- [x] EV charging: weekly targets, day overrides, two-phase plan (cheap/PV first, instant charging before the deadline), range
- [x] Thermal loads (e.g. aquarium cooler) controlled by switch devices, with min run/off times; `assets:` removed (#97 phase 4, #109)
- [x] Learned consumption forecast from HA statistics (heat pump: temperature-driven); power sensors and energy meters as history
- [x] Learning on by default for every consumer with an HA power sensor; static profiles only as fallback
- [x] Learned household baseline as residual (household meter minus separately learned consumers) (#65)
- [x] Learned thermal model for threshold devices, optional ambient temperature (#88)
- [x] Battery round-trip efficiency learned from measurements (#58)
- [x] `learned_pv`: PV forecast learned from measured production and Open-Meteo (#143, #144)
- [x] Driving habits learned per car (daily energy with P50/P80/P95, departure/arrival, plug-in probability); with `use_learned_habits` the plan charges ahead for the next days and expects the car back (#111, #201)
- [x] Power curve (taper by SoC) learned for house batteries and cars (#203, #204)
- [x] Learned spot price forecast for the days after the published prices (weather → load, wind and solar → price, with an 80 % band); own row on the Learning page and its own page (#205, #209, #210, #211)
- [x] Weather archive for `learned_pv` kept on disk, only new days fetched (#212)
- [x] Car SoC estimate rebuilt from the charger's history after a restart (#168)
- [x] Household baseline as a built-in device with its own live value, history and learning (#186, #187)

### Configuration (#97 phase 6, #114)
- [x] Configuration UI on top of the category schemas — Devices tab with the device list by category, forms generated from the schemas, "metered by" / "controlled by" / default-vehicle dropdowns; writes `config.yaml` in place and applies it without a restart
- [x] Changing a charger's default vehicle from the UI
- [x] Plugin settings declared per plugin (typed, validated at startup)
- [x] Configuration UI for the other sections (backends, tariffs, forecasts, optimizer, controller, server, logging, energy dashboard), with the whole file validated at startup
- [x] Secrets editable in the UI (stored in `secrets.yaml`, values write-only)
- [x] Reusable, schema-driven editor components (tables, lists, maps, load profiles, plugin forms)
- [x] One `meter` category: the meter without `metered_by` is the grid connection (`grid_meter` is gone)
- [x] Device plugin `tibber` renamed to `tibber_cloud` (next to `tibber_local`); the tariff type stays `tibber`
- [x] Friendly names for plugins, categories, capabilities and fields; defaults shown in the dropdowns; fields that depend on another choice only appear with it

### Project and documentation
- [x] Renamed to **Nornwatt** (repository `CyberDNS/nornwatt`, add-ons `nornwatt`, `nornwatt-edge`, `nornwatt-dev`)
- [x] License: Apache 2.0 (#155)
- [x] User documentation on [nornwatt.com](https://nornwatt.com) (own repository, stable / edge / main sites with a version picker): installation, first steps, configuration, a page per device type and preset, tariffs, forecasts, control and safety, savings, learning, HA integration, API/MCP
- [x] Documentation kept in step with the code: the configuration schema is exported to the docs on every push, releases move the docs to edge (#162); labels and hints written for UI and docs (#164)
- [x] Release v0.2.0 published on edge and stable (#163)
- [x] Release v0.3.0 on edge (2026-12-01) with alerts, support page, replay and the beta documentation (#200)
- [x] Obsolete notebooks, scripts, example data and duplicated docs removed (#208)
- [x] Data and privacy page, website privacy policy and legal notice, linked from every page (nornwatt.com #7); the site sets no cookies for visitors (only Cloudflare Access while private)
- [x] Domains: `nornwatt.org` and `nornwatt.eu` (incl. `www` and `edge`) redirect to `nornwatt.com` / `edge.nornwatt.com`; mail for `nornwatt.com` forwarded via Cloudflare Email Routing (`info@nornwatt.com`); SPF / DMARC / DKIM / null MX against spoofing on all three domains

### Onboarding and support
- [x] Zero-config start that never blocks: no / empty / invalid config starts in a "configuration needed" state with the problems in the UI; the add-on connects to its own Home Assistant automatically (#133)
- [x] Issue forms for device requests and problem reports; version shown in the UI (#101, #141)
- [x] Alerts: health checks with hysteresis; Nornwatt UI (page, notices, status bar), Home Assistant notification bell, optional push, MQTT problem sensors, `GET /api/alerts` and MCP (#67) (#191)
- [x] Support page: anonymised support bundle with a preview of every file, optional age encryption for the maintainers, replay scenario (#102, #193)
- [x] Replay: optimizer inputs recorded for every plan; `nornwatt replay plans|simulate` re-makes past plans or simulates a window with another config, from a database copy or a support bundle (#68, #194)
- [x] Config UI: one signed entity or separate import/export entities (#153); faster Learning page (#154)

### Savings and accounting
- [x] Predicted (day-ahead) vs. real savings KPIs
- [x] Comparison against a simulated uncontrolled house, with a ledger on both sides (#82)
- [x] Battery standby, idle drift and forced recharge shared with the simulated house
- [x] Uncontrolled car recalculated after an early unplug
- [x] Threshold devices included; per-device savings panels (#89)
- [x] Stored energy counted ("incl. stored energy"), learned battery efficiency in the savings tracker, `own_meter` setting for batteries with their own meter (#122)
- [x] Battery wear counted in both houses (#147); stored energy valued correctly in older slots (#142)
- [x] One baseline for the uncontrolled house, every device on its own logic with a baseline profile per device; planned saving shown next to the realized one; recorded slots recomputed (#170, #171, #178)
- [x] Uncontrolled battery: leaves at the meter what the real one leaves while regulating (#184); resync only at a shared SoC limit and with the real ledger's cost (#181, #188)
- [x] Resync at a battery limit no longer refills the uncontrolled battery (#195); a recompute books threshold devices again (#198)
- [x] Realized, planned and day-ahead savings per device (#202)

### UI, integration and operations
- [x] Built-in web UI: live state, plan, savings charts, per-vehicle plan views (embeddable)
- [x] MQTT to Home Assistant: EV entities, charging state, range, price curve, savings KPIs, non-HA devices as sub-devices
- [x] Read-only REST API and MCP endpoint with token
- [x] Docker image (GHCR), HA add-on (stable / dev / edge), release promotion model
- [x] UI refresh (#115): sidebar with Overview / Devices / Insights / System, status bar and attention notices, Settings area, pages for cars, batteries and loads, light and dark theme; takes over the screen inside Home Assistant (2026.2+) (#116)
- [x] Device-centred UI (#117): a page per device with plan, history, savings and learned model; All devices; Home as a house overview (power flow, today's timeline, next actions) (#120)
- [x] Compact history (#118): 5-minute and hourly roll-ups instead of every reading
- [x] Logo, Home Assistant sidebar entry and logo button, time-only chart interaction (#119, #121)
- [x] Optional `api_url` for Tibber and Forecast.Solar to run against a local test server; isolated dev/test stacks per worktree
- [x] Pages in the order of time (now, future, past), devices grouped by purpose, composed devices (#166); heating and appliance pages, today's energy per device (#185)
- [x] Home: consumption by purpose, grid energy per tariff, energy-flow diagram (#182)
- [x] Add-on: dev versions newer than the last release, image pinned by version, add-on README generated from the code (#177, #179)

---

## Next: closed beta (milestone "Closed beta", all issues done)

Everything marked done above is deployed on the live installation. Done for the beta: fail-safe (tested live),
observe mode, zero-config start, alerts, support page, issue forms, tariffs incl. ENTSO-E and Luxembourg power charges,
plan explanations, user guide with troubleshooting and a beta-tester page (#136), license, compatibility and rollback
rules in `RELEASE.md` (#137). Left:

- [x] Release v0.3.0 on edge (2026-12-01)
- [ ] Invite the first 3–5 testers (tester overview kept privately)

## Next: vehicles

- [ ] Per-car minimum SoC and force charge as a forced load in planner and savings simulation (#99)
- [ ] Use the car's own plug sensor for chargers that cannot report a plug state; tune when a car charges right after plug-in

## Next: plan quality

- [ ] Baseline shape scaled by day length / season (left out of #65)
- [x] Multi-day price forecasts (#205) and an outlook on the days after the plan: the same MILP in hourly steps on estimated prices, for deadlines and expensive days after the horizon (#110)
- [ ] What-if for the uncontrolled house: try other baseline settings by replaying the history, and keep the inputs for it (#176)
- [x] Cars over several days: every target of the week and the driving in between in one plan, on by default once the habits are learned (follows #110, #111)
- [ ] Outlook: choose the caution with estimated prices by replay over several weeks of recorded outlooks (#110)
- [ ] MILP scalability: instrumentation, fewer binaries, warm start, coarser far horizon (#72); not urgent since `precision: 0.1`

## Later: features

- [ ] Phase-aware EV charging: fuse limit, 1/3-phase switching; first check the openWB interface (#69)
- [ ] Time-variable grid fees (§14a EnWG Modul 3), later §14a dimming (#71); the fees can already be a `time_of_use` tariff on top of the energy price (`base:`, #104), still open: operator examples, fee shown separately in the UI
- [ ] Combine tariffs: bill on one, take fallback and estimated prices from another (#206)
- [ ] Heat pump as controllable load via SG-Ready (#66); climate / water heater control via HA already possible with `homeassistant_thermostat` (#130)

## Community readiness

- [x] Generic devices via Home Assistant entities for all categories, with presets (#106); still open: presets marked "not yet" verified on real installations
- [ ] Generic devices: OCPP 1.6J (#107), Modbus SunSpec (#108)

## Platform

- [ ] Plugin discovery via entry points
- [ ] Plugin developer guide
- [x] Configuration UI for everything in `config.yaml` and `secrets.yaml` (#97 phase 6)
- [x] Start without a `config.yaml`: configured in the UI, never blocked by config errors (#133)

## Housekeeping (outside the repo)

- [x] Home Assistant leftovers from ioBroker removed (2026-11-24): Zendure Solarflow MQTT sensors and charge-mode text entity, Tibber adjusted price list (its "Home Old" chart now uses Nornwatt's price curve), Energy AI actions sensor, the ioBroker restart automation
- [x] ioBroker container stopped on bear (2026-11-24), kept for now
- [ ] Remove the ioBroker container and its appdata once nothing has been missed
- [ ] Legal notice: replace the "Address" placeholder with the postal address before nornwatt.com goes public
- [ ] Before going public: check that Cloudflare Web Analytics, Zaraz and Bot Fight Mode are off, then remove Cloudflare Access
- [ ] `nornwatt.com` DMARC: after 1–2 weeks of reports go from `p=none` to `p=quarantine`, then `p=reject`
- [x] `push_soc_to_charger: false` for both cars (openWB reads the SoC from Home Assistant directly)

---

## Out of scope

- Cloud-hosted SaaS version
- Mobile app (the web UI is responsive; PWA is sufficient)
- Cloud services in the control path when a local interface exists
