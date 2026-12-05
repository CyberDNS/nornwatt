# Development

See [ARCHITECTURE.md](../ARCHITECTURE.md) for the technical design,
[DOMAIN_MODEL.md](../DOMAIN_MODEL.md) for the device model and
[RELEASE.md](../RELEASE.md) for releases.

## Backend

Python 3.14 with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --extra dev        # the project and pytest
uv run pytest              # the test suite, as CI runs it
uvx ruff check src tests   # lint
uv run nornwatt config.yaml --db data/history.db
```

## Support bundles

Problem reports from the Support page come with a support bundle
(`src/nornwatt/support/`). Encrypted bundles (`…-encrypted.zip`: a README and
`bundle.zip.age`) need the maintainers' identity file, the private half of
`DEFAULT_RECIPIENT` in `support/bundle.py`:

```bash
uv run python scripts/support_bundle.py extract nornwatt-support-…-encrypted.zip \
    -i path/to/support-identity.txt -o bundle-123/
cat bundle-123/summary.txt
```

`extract` unpacks every file and writes `summary.txt` (version, window, report,
devices). Plain bundles need no `-i`. The `age` tool works too: unzip, then
`age -d -i <identity> bundle.zip.age > bundle.zip`.

What is in a bundle: `manifest.json` (format, window, sections, the user's
report), `system.json`, `devices.json`, `config.yaml` (anonymised),
`status.json` and `plan_inputs.json` (when the bundle was made), `plans.json`
(the plan running at the window's start and those made in it, at most 24),
`execution.json`, `savings.json`, `log.txt`, and `scenario/` in the layout of
the dev-stack scenarios (`meta.json`, `series.json.gz` with
`<device>.power_w` / `<device>.soc_pct` every 5 minutes, `plans.json` with the
day-ahead prices and PV forecast per day, `ledger.json` with the batteries'
cost history; `extract` adds an empty `energy_prefs.json` and
`statistics.json.gz`), and `plan_inputs/` with what each plan was made from.
A bundle can be replayed like a database (next section).

A new key pair (if the identity is lost, old bundles can no longer be read):
`uv run python scripts/support_bundle.py keygen -o <file>`, then put the
printed `age1…` key into `DEFAULT_RECIPIENT`.

## Replaying past plans

Every plan is stored with the optimizer's inputs it was made from
(`plan_snapshots.inputs`, `src/nornwatt/replay/inputs.py`): device states,
battery and threshold-device limits, forecasts, the price schedules the
tariffs gave, car goals, cost bases, power charges, thermal models and the
moment it was made. `nornwatt replay` makes those plans again with the code
it runs from, offline, from a copy of the database or from a support bundle:

```bash
# a copy of the add-on's database (opened read-only)
uv run nornwatt replay plans    nornwatt.db --from 2026-11-28 --to 2026-11-30
uv run nornwatt replay simulate nornwatt.db --from 2026-11-28 --to 2026-11-30 --config alt.yaml
# a support bundle (-i: identity file of an encrypted one)
uv run nornwatt replay plans bundle-encrypted.zip -i support-identity.txt --from … --to …
```

* **`plans`** makes every plan of the window again and compares it with the
  plan made then: the planned grid cost of its horizon, the energy left in
  the batteries at its end, *net Δ* (cost minus the value of that energy at
  the cost basis), the largest difference in planned power per device over
  the first 4 hours, and the solve time. `≈` marks plans as good as the one
  made then within the solver's tolerance (the MIP gap of the precision):
  between such plans the devices can differ.
* **`simulate`** runs the window again with the measured load and PV, the
  batteries following plans made again at the moments they were made, each
  from the batteries' *simulated* state of charge. The batteries follow the
  control loop's rules (`StorageControlContributor`) within their limits and
  efficiencies; cars and threshold devices do what they did. Both houses, the
  real and the simulated one, are scored by the savings accounting
  (`core/savings_rebuild`), with the same battery limits (those of `--config`
  if given). Run it once without `--config` first: the difference between the
  real and the simulated house then is the noise of the simplified control.
* **`--config alt.yaml`** replaces the optimizer settings (step, precision,
  horizon) and the battery and threshold-device limits by those of another
  configuration (devices matched by id; no plugins are built, no secrets
  needed). **Other code**: run the command from another checkout.
  `--json FILE` writes everything.
* **The outlook (#110)** is recorded with each plan: how far it reached, the
  estimated prices and their upper edge, and the forecasts of those days.
  `--outlook-hours 0` makes the plans without it (as before #110),
  `--outlook-hours 48` with at most two days of it, and
  `--outlook-price-margin 0.5` plans it halfway towards the upper edge of the
  estimated prices' range. `simulate` with and without the outlook over the
  same weeks shows what it is worth for the batteries; cars do what they did,
  so what the outlook changes for a car is only seen in `plans`.

Plans made in the container and replayed here can differ within the solver's
tolerance (another HiGHS build, another search path). To measure a change,
replay the window with both versions and compare the two runs, not each with
the plans made then. Plans from before inputs were recorded are skipped.

## Developing the web UI

The UI lives in `frontend/` (Vue 3, Vite, Tailwind, shadcn-vue components in
`frontend/src/components/ui/`) and needs Node 24:

```bash
cd frontend
npm ci
npm run build        # type check + build into src/nornwatt/frontend/, which the server serves
npm test             # unit tests
NORNWATT_API=http://localhost:8088 npm run dev   # dev server with hot reload, API calls go to a running Nornwatt
```

The build output is not in git; the container image builds it (`Dockerfile`),
and a checkout without it serves a page that says how to build it. The sidebar
is defined in `frontend/src/nav.ts`, the settings categories in
`frontend/src/settings.ts`.
