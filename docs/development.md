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
day-ahead prices and PV forecast per day; `extract` adds an empty
`energy_prefs.json` and `statistics.json.gz`). Replaying it against changed
code or config is #68.

A new key pair (if the identity is lost, old bundles can no longer be read):
`uv run python scripts/support_bundle.py keygen -o <file>`, then put the
printed `age1…` key into `DEFAULT_RECIPIENT`.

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
