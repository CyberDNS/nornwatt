"""Check the documentation against the current configuration schema.

    uv run python scripts/check_docs.py [path/to/nornwatt.com]

Exports the schema into the documentation checkout, installs its packages from
the lockfile when they are missing or older than it, runs ``npm run check``
there and exits with its result.  The checkout is the sibling ``nornwatt.com``
directory, or the argument, or ``$NORNWATT_DOCS``.  ``src/data/schema.json`` is
owned by the sync workflow on the documentation side, so it is put back as it
was afterwards.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fail(message: str) -> int:
    print(f"check_docs: {message}", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    given = argv[1] if len(argv) > 1 else os.environ.get("NORNWATT_DOCS")
    docs = Path(given).expanduser() if given else ROOT.parent / "nornwatt.com"
    if not (docs / "package.json").is_file():
        return fail(
            f"no documentation checkout at {docs}; clone CyberDNS/nornwatt.com there "
            "or pass its path (or set NORNWATT_DOCS)"
        )
    npm = shutil.which("npm")
    if shutil.which("node") is None or npm is None:
        return fail("Node.js and npm are missing; install Node 24")

    modules = docs / "node_modules"
    lock = docs / "package-lock.json"
    stamp = modules / ".package-lock.json"
    if not stamp.is_file() or stamp.stat().st_mtime < lock.stat().st_mtime:
        if subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=docs).returncode:
            return fail(f"npm ci failed in {docs}; check the network and the npm registry")

    schema = docs / "src" / "data" / "schema.json"
    original = schema.read_bytes() if schema.is_file() else None
    try:
        with schema.open("wb") as out:
            exported = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "export_docs_schema.py")],
                stdout=out,
                cwd=ROOT,
            )
        if exported.returncode:
            return fail("exporting the schema failed (see above)")
        return subprocess.run([npm, "run", "check"], cwd=docs).returncode
    finally:
        if original is None:
            schema.unlink(missing_ok=True)
        else:
            schema.write_bytes(original)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
