# Nornwatt: development notes

## Python environment
- **Python 3.14**, the same version as CI (`.github/workflows/tests.yml`) and the
  container image (`Dockerfile`, `PYTHON_VERSION=3.14`). `.python-version` pins it,
  so `uv` selects it automatically.
- Do not use 3.15 (or another newer interpreter that happens to be installed):
  some dependencies have no prebuilt wheels for it yet (e.g. `rpds-py`, which then
  needs a Rust toolchain to build), and that's not what runs in production.
- Set up or refresh the venv (also in a fresh git worktree; venvs are not shared
  between worktrees):

  ```bash
  uv sync --extra dev        # installs the project + pytest from uv.lock
  ```

  `pytest` is in the `dev` *extra* (`[project.optional-dependencies]`), not in the
  `dev` dependency group, so a plain `uv sync` doesn't install it.

## Tests and lint
```bash
uv run pytest              # the fast tests (a bit over a minute): run this while working
uv run pytest --slow       # all tests, as CI runs them: once before a pull request
uv run ruff check src tests scripts   # lint, as CI runs it (rules: [tool.ruff.lint] in pyproject.toml)
uv run python scripts/check_docs.py   # documentation check (see Documentation below)
```
New or changed code should pass `ruff check` cleanly.

- **Test the limit values only**: just below, at and just above a limit, and the special
  values. No sweeps or loops over combinations of inputs that each run the planner, fit a
  model or start the application, neither as a test nor as a script to check a change.
  A bug gets a regression test for its case and its edges. To compare old and new code,
  replay a handful of cases.
- **No long-running tests**: a test fails when its setup or call takes longer than 3 s
  (`tests/conftest.py`; the hard limit on a busy machine, aim for well under a second). Make it fast (short horizon, hourly steps, no real waits); only a
  test that must be slow (an external tool, a real wait) is marked `@pytest.mark.slow` and
  then runs only with `--slow`. A solve that is slow in a test is a finding to look at.
- While working, run the tests of the area you change (`docs/development.md` lists them)
  and the whole suite once at the end. Do not run a command that can take more than a few
  minutes without saying why.

## Web UI (`frontend/`)
- Vue 3 + Vite + Tailwind + shadcn-vue; needs Node 24. The build goes to
  `src/nornwatt/frontend/` (gitignored), which is what the server serves.
- A fresh worktree has no build: `cd frontend && npm ci && npm run build`.
  Without it `/` only says how to build, and the browser tests skip.

```bash
cd frontend
npm run build              # vue-tsc + vite build
npm test                   # vitest
uv run --with playwright pytest tests/e2e   # browser tests against the build (from the repo root)
```
- Playwright is pinned to **1.65.3** in the `dev` extra (`uv sync --extra dev`); its Chromium
  (build 1255) is installed once with `uv run --with playwright==1.65.3 playwright install chromium`.
  Without the browser `pytest tests/e2e` stops with one error. A newer Playwright is a deliberate
  change of the pin plus one browser install, outside a review run.

## Config conventions
- **Power that goes both ways offers the single/split switch, everything else asks for one entity.**
  Wherever the config takes a power value from Home Assistant (a capability binding, `history:`,
  anything new), the file accepts both forms — one signed entity (`entity`) or one entity per
  direction (`import_entity` / `export_entity`) — and the form is built from
  `plugins/_homeassistant/bindings.binding_specs()`. The UI shows the "Read from: one entity /
  separate …" switch (the `source` selector is UI-only, never in the file) only for the values a
  category names in `two_way` (a grid meter, a battery): many integrations only offer the split
  pair (e.g. SMA: battery charge and discharge power), and a split pair keeps both directions of
  an hour apart. PV, chargers, loads and energy counters have one direction, so the form asks for
  one entity; a pair already in the file stays editable. Name the directions for the device
  (`CHARGE_DISCHARGE` for batteries and cars, `IMPORT_EXPORT` otherwise).
- **The sign of a power sensor is never a bare setting.** The form shows what the sensor says now
  in words ("Now 2.4 kW, producing") with a switch to reverse it, and for a device with one
  direction sets it from the sensor's last week.
- **Every setting has a place on the device page**: `ParamSpec.group` names the card (none: the
  device itself, `control`, `costs`, `learning`), `advanced` puts it into the expert settings.
  A new device may only ask for what has no sensible default. Ask for a value once.

## Documentation (CyberDNS/nornwatt.com)
- The user documentation is a separate repository, `CyberDNS/nornwatt.com` (checkout: `~/repos/nornwatt.com`),
  with one branch per channel: `main` (dev), `edge`, `stable`. Its README has the rules.
- **A change a user can see needs a documentation change in the same task**: a new device type, preset, tariff or
  forecast; a new or renamed setting, a changed default; changed behaviour (control, fail-safe, savings, learning);
  a new or changed page of the UI. Make it on a branch of the same name against the documentation's `main`, and
  link the two pull requests. Say "not needed" with the reason in the pull request when there is nothing to
  document (refactoring, tests, internal fixes).
- Settings tables are built from the configuration schema, so labels, descriptions and defaults in the plugin and
  category specs are user documentation: write them for a user (`label=`, `description=`). `scripts/export_docs_schema.py`
  exports the schema; `.github/workflows/sync-docs.yml` sends it to the documentation on every push to `main` (and of a release branch, to the documentation's branch of the same name), and the
  documentation's build fails when a type or preset has no page.
- To check before pushing: `uv run python scripts/check_docs.py [path to the documentation checkout]`
  (default: the sibling `nornwatt.com`, or `$NORNWATT_DOCS`). It exports the schema, runs `npm ci` there when
  the packages are missing or out of date, runs `npm run check` and leaves `schema.json` as it was. It fails with
  one line when the checkout, Node or the install is missing.
- Promotion follows the release: publishing a release opens the documentation's `main` → `edge` pull request,
  "Promote to prod" opens `edge` → `stable` for that version.
