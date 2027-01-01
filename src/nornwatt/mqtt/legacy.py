"""Retained topics of earlier versions that are removed from the broker."""

from __future__ import annotations

import asyncio

import aiomqtt

from .topics import _DISC

# Sensors of the previous (predicted vs. real) accounting: their discovery
# configs are cleared so Home Assistant removes the entities.
# Retained discovery topics are all in once none arrived for this long.
_RETAINED_QUIET_S = 1.0

_REMOVED_SAVINGS_UIDS = ("savings_predicted", "savings_deviation", "savings_predicted_last_plan")


# ------------------------------------------------------------------
# Pure helpers — Discovery config generation
# ------------------------------------------------------------------

#: Prefix of the discovery object ids of vehicle entities.
_VEHICLE_OBJECT_PREFIX = "nw_ev_"


#: Topic root and discovery object-id prefix of the former name, Energy
#: Assistant: their retained messages are cleared so Home Assistant removes the
#: old entities (the new ones come under ``nornwatt``).
_LEGACY_BASE = "energy_assistant"
_LEGACY_OBJECT_PREFIX = "ea_"


async def _legacy_topics(client: aiomqtt.Client, quiet_s: float | None = None) -> set[str]:
    """Retained topics left by the former name (Energy Assistant).

    Its state topics under ``energy_assistant/`` and its discovery configs
    (object ids ``ea_…`` whose config points at an ``energy_assistant`` topic or
    device, so another integration's ``ea_`` entities stay untouched).
    """
    patterns = (f"{_DISC}/+/+/config", f"{_LEGACY_BASE}/#")
    found: set[str] = set()
    for pattern in patterns:
        await client.subscribe(pattern)
    try:
        messages = aiter(client.messages)
        while True:
            try:
                message = await asyncio.wait_for(anext(messages), timeout=_RETAINED_QUIET_S if quiet_s is None else quiet_s)
            except (TimeoutError, StopAsyncIteration):
                break
            if not (message.retain and message.payload):
                continue
            topic = str(message.topic)
            parts = topic.split("/")
            legacy_state = parts[0] == _LEGACY_BASE
            legacy_config = (len(parts) == 4 and parts[0] == _DISC
                             and parts[2].startswith(_LEGACY_OBJECT_PREFIX)
                             and _LEGACY_BASE.encode() in bytes(message.payload))
            if legacy_state or legacy_config:
                found.add(topic)
    finally:
        for pattern in patterns:
            await client.unsubscribe(pattern)
    return found


async def _stale_vehicle_topics(
    client: aiomqtt.Client, current: set[str], quiet_s: float | None = None,
    prefixes: tuple[str, ...] = (_VEHICLE_OBJECT_PREFIX,),
    keep: tuple[str, ...] = (),
) -> set[str]:
    """Retained discovery topics of vehicle (and alert) entities that are not
    in *current*: those whose object id starts with one of *prefixes*.

    They belong to vehicles that were removed from the configuration (or
    renamed) and to alerts of removed devices; clearing them makes Home
    Assistant remove the entities.  Object ids starting with one of *keep*
    stay: those of a vanished vehicle whose data may still move to a new id.  Reads the broker's retained discovery
    messages until none arrives for *quiet_s*.
    """
    pattern = f"{_DISC}/+/+/config"
    stale: set[str] = set()
    await client.subscribe(pattern)
    try:
        messages = aiter(client.messages)
        while True:
            try:
                message = await asyncio.wait_for(anext(messages), timeout=_RETAINED_QUIET_S if quiet_s is None else quiet_s)
            except (TimeoutError, StopAsyncIteration):
                break
            topic = str(message.topic)
            parts = topic.split("/")
            if (len(parts) == 4 and parts[2].startswith(prefixes)
                    and not (keep and parts[2].startswith(keep))
                    and message.retain and message.payload and topic not in current):
                stale.add(topic)
    finally:
        await client.unsubscribe(pattern)
    return stale
