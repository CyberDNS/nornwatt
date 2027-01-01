# Development

See [ARCHITECTURE.md](../ARCHITECTURE.md) for the technical design,
[DOMAIN_MODEL.md](../DOMAIN_MODEL.md) for the device model and
[RELEASE.md](../RELEASE.md) for releases.

## Backend

Python 3.14 with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --extra dev        # the project and pytest
uv run pytest              # the fast tests (a bit over a minute)
uv run pytest --slow       # all tests, as CI runs them
uv run ruff check src tests scripts   # lint, as CI runs it
uv run python scripts/check_docs.py   # documentation check against the sibling nornwatt.com
uv run nornwatt config.yaml --db data/history.db
```

### Tests

The suite stays fast by two rules, both enforced in `tests/conftest.py`:

* **Slow tests run on demand.** A test marked `@pytest.mark.slow`, and every
  browser test in `tests/e2e`, is skipped unless pytest is given `--slow`
  (the browser tests also run when the command names `tests/e2e`).
  Browser tests need Playwright **1.65.3**, pinned in the `dev` extra of
  `pyproject.toml`, and its Chromium build 1255. Install the browser once:
  `uv run --with playwright==1.65.3 playwright install chromium`; then
  `uv run --with playwright pytest tests/e2e` runs them. When the command
  names `tests/e2e` and the browser is missing it stops with one error;
  `--slow` alone (CI, no browser) skips them with one reason. Moving to a newer
  Playwright is a deliberate change of the pin plus one browser install, done
  outside a review run.
  The browser tests share one Chromium (`tests/e2e/conftest.py`): a test takes
  `page` (a fresh browser context of its own; a module sets `context_options`
  for another window) or `open_page` for a phone, and does not launch a browser
  itself. A mocked API server or an app whose tests only read is started once per
  module; a test that changes the app's config or data starts its own. While
  the browser is open, a coroutine in a test runs with `run_async`
  (`test_first_start.py`), not `asyncio.run`.
  CI runs with `--slow`; while working on a change the plain run is enough.
* **A time budget.** Any other test fails when its setup or its call takes
  longer than 3 s (`NORNWATT_TEST_BUDGET_S`; CI allows more, `0` turns it
  off). That is the hard limit on a busy machine: a test should take well
  under a second. A test that trips it is made fast, or marked `slow` when it has to be
  slow (an external tool, a real wait). A test over the budget is run once more
  and fails only when it is over it again, so a machine that is busy for a
  moment does not fail the run.

Writing tests:

* **Test the limit values, not ranges.** A behaviour is tested just below, at
  and just above its limits and at its special values. No sweeps or loops
  over combinations of inputs that each run the planner, fit a model or start
  the application: a bug gets a regression test for its case and its edges.
* **Keep a plan small**: a short horizon, hourly steps unless the quarter hour
  is the point, one battery or car. A solve that takes more than a fraction
  of a second in a test is a finding (an input that makes the model hard),
  not something to wait for.
* **No real waits.** Delays of the application are module constants a test
  sets to zero (the first poll's warm-up is off for every test); use a clock
  the test controls instead of `sleep`.
* To compare old and new code while working on a change, replay a handful of
  cases, not hundreds.

Run the tests of the area you change while working, and the whole suite once
at the end:

```bash
uv run pytest tests/nornwatt/test_milp_optimizer.py tests/nornwatt/test_plan_*.py   # planner
uv run pytest tests/nornwatt/test_ev_*.py tests/nornwatt/test_vehicle*.py          # cars
uv run pytest tests/nornwatt/test_savings*.py                                      # savings
uv run pytest tests/nornwatt/test_*_api.py tests/nornwatt/test_zero_config_start.py   # the running application
uv run pytest --durations=15                                                       # the slowest tests
```

### Comparison profiles and the tick time

Every savings comparison profile (`core/savings/profiles`) runs its own tracker on every control tick, and
the log says how long they took once per slot ("Savings: N comparison profiles booked in … ms"). Measured
on the development VM with two batteries: 8 trackers take about 0.6 ms per tick (0.075 ms each), the
slot rows of all of them go to the database in one commit (`storage.batch()`). A new profile is filled
from the 5-minute history on the ticks after it is made, one profile per tick. `MAX_USER_PROFILES` (5,
next to up to 5 built-ins) keeps that well under a second per slot; check the logged time on a real
installation before raising it.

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
  (`core/savings/rebuild`), with the same battery limits (those of `--config`
  if given). Run it once without `--config` first: the difference between the
  real and the simulated house then is the noise of the simplified control.
* **`--config alt.yaml`** replaces the optimizer settings (step, precision,
  horizon) and the battery and threshold-device limits by those of another
  configuration (devices matched by id; no plugins are built, no secrets
  needed). **Other code**: run the command from another checkout.
  `--json FILE` writes everything.
* **The outlook (#110)** is recorded with each plan: how far it reached, the
  estimated prices and the edges of their range, and the forecasts of those
  days. `--outlook-hours 0` makes the plans without it (as before #110), and
  `--outlook-hours 48` with at most two days of it.
* **Caution with estimated prices**: `--estimated-price-caution 1` counts a
  battery's grid charging at an estimated price at the upper edge of its range,
  and grid-bought energy used at an estimated price at the lower edge (0 = the
  estimate, as plans recorded before the setting). Plans recorded before the
  lower edge was recorded have only the upper one (and only with an outlook);
  the replay mirrors it at the estimate. `simulate` with and without the outlook over the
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
npm run lint         # the check of the UI's texts (below)
NORNWATT_API=http://localhost:8088 npm run dev   # dev server with hot reload, API calls go to a running Nornwatt
```

The build output is not in git; the container image builds it (`Dockerfile`),
and a checkout without it serves a page that says how to build it. The sidebar
is defined in `frontend/src/nav.ts`, the settings categories in
`frontend/src/settings.ts`.

### Texts of the UI

Every text the frontend writes itself comes from a catalogue, keyed by a
stable id, so the UI can be translated (vue-i18n, `frontend/src/i18n/`).
English is the source language and the only one so far.

- **Where the texts are**: `frontend/src/i18n/locales/en/`, one JSON file per
  area (`nav.json`, `home.json`, `devices.json`, `savings.json`, …), each with
  the area as its one top-level key. Another language is a folder of its own
  next to `en/`, with the same files and an `index.ts`; it is loaded only when
  it is chosen, so it does not make the bundle bigger.
- **Adding a text**: put it into the area's file and use it by its id: in a
  template `{{ $t('home.flow.title') }}` or `:title="$t('…')"`, in a script or
  a helper module `import { t } from '@/i18n'`. A text that is built when a
  module is loaded (a constant table of labels) has to become a function, so
  it follows the language.
- **Naming the id**: `area.part.what`, in camelCase (`savings.levels.title`,
  `devices.selfTest.passed`). The area is the page or the part of the UI the
  text belongs to (`nav`, `shell`, `common`, `home`, `alerts`, `devices`,
  `cars`, `calendars`, `savings`, `plan`, `learning`, `settings`, `support`,
  `backup`). Keep an id when the English changes slightly; give it a new one
  when the meaning changes.
- **Whole sentences**: a sentence is one message with named parameters
  (`"since {when}"`, `"{name} is not responding."`), never glued together from
  pieces, because other languages order the words differently. Where a part
  of a sentence is markup (a link, a bold figure), use `<i18n-t keypath="…">`
  with a named slot for it.
- **Numbers, dates and units** go into a message already formatted by
  `lib/format` (`{ value: fmtKwh(x) }`); the catalogue does not format.
- **Counts** use plural forms, separated by `|` in the order zero, one, two,
  few, many, other, leaving out the ones the language does not use (English:
  `"{n} device | {n} devices"`), and are called with the count:
  `t('devices.count', { n: fmt(count) }, count)`. The form is chosen by the
  browser's plural rules (`i18n/plural.ts`).
- **Special characters** in a message: `{'@'}`, `{'|'}`, `{'{'}` and `{'}'}`
  for a literal `@`, `|`, `{` or `}`.
- **Text from the backend** (alert titles and messages, labels and
  descriptions of the settings, the reasons of the plan, self-test results) is
  not in this catalogue. It is shown through `backendText()`
  (`i18n/backend.ts`), the one place where it can be translated later. Names
  and other data (device names, entity ids) are shown as they are.
- **The pseudo-language**: open the UI with `?pseudo=1` (before the `#`, e.g.
  `http://localhost:5173/?pseudo=1#/savings`), and every text from the
  catalogue is accented, bracketed and a little longer (`⟦Šàvíñĝš~~⟧`).
  Anything plain on such a page is backend text, data, or a text that was
  missed. `?pseudo=0` switches it off again (it is remembered in the browser).
  `tests/e2e/test_pseudo_language.py` opens the main pages this way.
- **A missing id** warns in the browser console and shows as `⟬the.id⟭` in
  development (and with the pseudo-language on); `src/i18n/i18n.test.ts` fails
  when the sources use an id that is not in the English catalogue.
- **The check** (`npm run lint`, in CI): ESLint with only the i18n rules of
  `@intlify/eslint-plugin-vue-i18n` (`frontend/eslint.config.js`). It fails on
  text a user can read written inline in a template (text, and attributes such
  as `title`, `aria-label`, `placeholder`), on an id that is not in the
  catalogue and on a message that is not valid. Text without a letter (numbers,
  `—`, `·`), unit symbols and a few names (Nornwatt, Home Assistant) are allowed.

