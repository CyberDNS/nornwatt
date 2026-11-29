"""The running Nornwatt version, for the UI, logs and problem reports.

The release version comes from the installed package (``pyproject.toml``).
Container images also carry the build they were made from, baked in by
``docker-publish.yml`` as environment variables:

``NORNWATT_COMMIT``
    The git commit the image was built from.
``NORNWATT_CHANNEL``
    ``dev`` for builds of ``main`` (newer than the last release, so the
    version alone doesn't identify them); empty for release tags.
``NORNWATT_VERSION``
    The version of a dev build, e.g. ``0.2.1-dev.20261129153012``
    (``scripts/dev_version.sh``): the same version the Home Assistant add-on
    and the image tag carry. Empty for release tags.

A dev build shows as ``0.2.1-dev.20261129153012``, a release as ``0.2.0``.
A dev image built without ``NORNWATT_VERSION`` (by hand) shows as
``0.2.0-dev+1a2b3c4``.
"""

from __future__ import annotations

import os
from functools import cache
from importlib.metadata import PackageNotFoundError, version

_PACKAGE = "nornwatt"


@cache
def version_info() -> dict[str, str | None]:
    """``{"version", "release", "channel", "commit"}`` of the running build."""
    try:
        release = version(_PACKAGE)
    except PackageNotFoundError:  # running from a source tree without install
        release = "0.0.0"
    commit = os.environ.get("NORNWATT_COMMIT", "").strip()[:7] or None
    channel = os.environ.get("NORNWATT_CHANNEL", "").strip().lower() or None
    label = os.environ.get("NORNWATT_VERSION", "").strip()
    if not label:
        label = release
        if channel:
            label += f"-{channel}"
        if channel and commit:
            label += f"+{commit}"
    return {"version": label, "release": release, "channel": channel, "commit": commit}


def version_label() -> str:
    """The version as shown to users, e.g. ``0.2.0`` or ``0.2.1-dev.20261129153012``."""
    return version_info()["version"]  # type: ignore[return-value]
