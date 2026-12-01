"""Open support bundles attached to problem reports (maintainers).

    # once: the maintainers' key pair (keep the identity file private!)
    uv run python scripts/support_bundle.py keygen -o ~/.config/nornwatt/support-identity.txt

    # unpack a bundle (encrypted or not) into a folder
    uv run python scripts/support_bundle.py extract nornwatt-support-…-encrypted.zip \
        -i ~/.config/nornwatt/support-identity.txt -o bundle-123/

    # only decrypt: the plain bundle zip
    uv run python scripts/support_bundle.py decrypt nornwatt-support-…-encrypted.zip -i … -o bundle.zip

``extract`` writes the bundle's files and a ``summary.txt`` (version, window,
report, devices).  Its ``scenario/`` folder has the layout of the dev-stack
scenarios (``meta.json``, ``series.json.gz``, ``plans.json``, plus an empty
``energy_prefs.json`` and ``statistics.json.gz``).  The encrypted file is also
readable with the age tool: ``unzip`` it, then
``age -d -i <identity> bundle.zip.age > bundle.zip``.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import sys
import zipfile
from pathlib import Path

from nornwatt.support import age
from nornwatt.support.bundle import decrypt_bundle

_PREFIX = "nornwatt-support/"


def _plain(path: Path, identity_file: Path | None) -> bytes:
    data = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        encrypted = "bundle.zip.age" in zf.namelist()
    if not encrypted:
        return data
    if identity_file is None:
        sys.exit("the bundle is encrypted: give the identity file with -i")
    identity = next(
        line.strip() for line in identity_file.read_text().splitlines()
        if line.strip().startswith("AGE-SECRET-KEY-")
    )
    try:
        return decrypt_bundle(data, identity)
    except age.AgeError as exc:
        sys.exit(f"cannot decrypt: {exc}")


def _summary(files: dict[str, bytes]) -> str:
    manifest = json.loads(files.get("manifest.json", b"{}"))
    lines = [
        f"Nornwatt {manifest.get('nornwatt')}  (bundle format {manifest.get('format_version')})",
        f"Window:   {manifest.get('window', {}).get('start')} – {manifest.get('window', {}).get('end')}",
        f"Sections: {', '.join(manifest.get('sections', []))}",
        f"Names replaced: {manifest.get('anonymised', {}).get('placeholders')}",
    ]
    for key, value in (manifest.get("report") or {}).items():
        lines += ["", f"{key}:", value]
    if "system.json" in files:
        system = json.loads(files["system.json"])
        lines += ["", (f"Install: {system.get('install_type')}  Python {system.get('python')}  "
                      f"Home Assistant {system.get('home_assistant')}")]
    if "devices.json" in files:
        lines += ["", "Devices:"]
        for d in json.loads(files["devices.json"]):
            lines.append(f"  {d['id']:<28} {d['category']:<12} {d['type']}")
    return "\n".join(lines) + "\n"


def cmd_keygen(args: argparse.Namespace) -> None:
    out = Path(args.output)
    if out.exists():
        sys.exit(f"{out} exists: not overwriting a key")
    identity = age.generate_identity()
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"# public key: {age.recipient_of(identity)}\n{identity}\n")
    print(age.recipient_of(identity))


def cmd_decrypt(args: argparse.Namespace) -> None:
    Path(args.output).write_bytes(_plain(Path(args.bundle), args.identity and Path(args.identity)))
    print(args.output)


def cmd_extract(args: argparse.Namespace) -> None:
    plain = _plain(Path(args.bundle), args.identity and Path(args.identity))
    out = Path(args.output)
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        for name in zf.namelist():
            if name.startswith(_PREFIX) and not name.endswith("/"):
                files[name[len(_PREFIX):]] = zf.read(name)
    for name, content in files.items():
        target = (out / name).resolve()
        if out.resolve() not in target.parents:
            sys.exit(f"refusing to write outside {out}: {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    scenario = out / "scenario"
    if scenario.is_dir():
        if not (scenario / "energy_prefs.json").exists():
            (scenario / "energy_prefs.json").write_text("{}\n")
        if not (scenario / "statistics.json.gz").exists():
            with gzip.open(scenario / "statistics.json.gz", "wt") as f:
                json.dump({"metadata": [], "start": None, "rows": {}}, f)
    summary = _summary(files)
    (out / "summary.txt").write_text(summary)
    print(summary, end="")
    print(f"\n→ {out}/")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(required=True)

    p = sub.add_parser("keygen", help="make the maintainers' key pair")
    p.add_argument("-o", "--output", required=True, help="identity file to write (mode 600)")
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("decrypt", help="decrypt to the plain bundle zip")
    p.add_argument("bundle")
    p.add_argument("-i", "--identity", help="identity file (AGE-SECRET-KEY-…)")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_decrypt)

    p = sub.add_parser("extract", help="unpack a bundle into a folder")
    p.add_argument("bundle")
    p.add_argument("-i", "--identity", help="identity file (AGE-SECRET-KEY-…)")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_extract)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
