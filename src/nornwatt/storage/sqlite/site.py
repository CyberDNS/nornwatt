"""Values about the installation that are kept between starts, such as what
Home Assistant reported last for the home (``core/regional``).

Part of ``SqliteStorageBackend`` (``backend.py``); ``self`` is that object.
"""

from __future__ import annotations

import json
from typing import Any


class SiteStore:
    """One JSON value per key."""

    async def save_site_value(self, key: str, value: Any) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT INTO site_values (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )
        await self._db.commit()

    async def load_site_value(self, key: str) -> Any:
        """The value kept under *key*, None when there is none."""
        assert self._db is not None
        async with self._db.execute("SELECT value FROM site_values WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None
