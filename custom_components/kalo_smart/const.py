"""Constants for the KALO Smart integration.

Protocol-level constants live in the vendored client (``.api.const``); only
Home-Assistant-side configuration belongs here.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Final

DOMAIN: Final = "kalo_smart"

CONF_UPDATE_MODE: Final = "update_mode"

# How the integration keeps cloud state fresh.  KALO exposes no push channel to
# the tenant client, so the only choice is when to ask.  "On demand only" asks
# at startup, on reload, after every write, and whenever Home Assistant
# explicitly requests an entity update — and never in between.
MODE_ON_DEMAND: Final = "on_demand"

# Stored values are stable internal strings, never translated labels.  The
# periodic ones are their interval in seconds.
DEFAULT_UPDATE_MODE: Final = "1800"
UPDATE_MODE_OPTIONS: Final[tuple[str, ...]] = (
    MODE_ON_DEMAND,
    "300",
    "900",
    "1800",
    "3600",
)

# The official mobile app polls every 60 s while it is in the foreground.  That
# is not offered here: Home Assistant runs 24x7, and copying a foreground
# interval as a permanent background strategy would multiply the daily request
# volume against infrastructure that was never sized for it.
MIN_PERIODIC_INTERVAL: Final = 300

# Option name used before update modes existed.  Read once, for entries created
# by a pre-0.2.0 build; never written.
LEGACY_CONF_UPDATE_INTERVAL: Final = "update_interval"

# Room groups, room names and the room/device topology barely ever change, so
# they are refreshed on setup, on reload and on this slow cycle (task §12).
METADATA_INTERVAL: Final = timedelta(hours=6)

# One bounded follow-up refresh after a write, to catch the cloud -> LoRaWAN
# convergence that the immediate refresh is usually too early to see (task §9).
# This is a single one-shot timer, never a repeating fast-poll loop.
CONVERGENCE_REFRESH_DELAY: Final = timedelta(seconds=60)

# Production validation: the room endpoint accepts 20.5 unrounded (task §14).
TARGET_TEMPERATURE_STEP: Final = 0.5

# Backoff after repeated API failures (task §10).  Only ever *lengthens* the
# wait before the next attempt; the configured interval is never changed.
BACKOFF_BASE_SECONDS: Final = 60.0
BACKOFF_MAX_SECONDS: Final = 900.0

# Cognito error codes that mean "these credentials will never work again", as
# opposed to Cognito itself being unhealthy (task §30).
COGNITO_AUTH_FAILURE_CODES: Final = frozenset(
    {
        "NotAuthorizedException",
        "UserNotFoundException",
        "UserNotConfirmedException",
        "PasswordResetRequiredException",
    }
)

# Room.radiatorStatus values known to mean "the valve is calling for heat".
# The live API answers uppercase, the app's own icon switch is lowercase, so
# every comparison normalises case (task §18).
RADIATOR_STATUS_OFF: Final = "off"
RADIATOR_HEATING_STATUSES: Final = frozenset({"lew", "warm", "hot"})


def resolve_update_interval(options: Mapping[str, Any]) -> int | None:
    """Return the background refresh interval in seconds, or ``None``.

    ``None`` means on-demand only: the coordinator runs no periodic cycle at
    all, which is what ``DataUpdateCoordinator`` does with no update interval.

    An entry written by a pre-0.2.0 build still carries the old
    ``update_interval`` option, whose 60 s and 120 s choices no longer exist.
    Those are rounded **up** to the nearest mode still on offer, so a migrated
    entry never polls more often than the user last agreed to.
    """
    mode = options.get(CONF_UPDATE_MODE)
    if mode is None:
        legacy = options.get(LEGACY_CONF_UPDATE_INTERVAL)
        if legacy is None:
            mode = DEFAULT_UPDATE_MODE
        else:
            periodic = sorted(
                int(value) for value in UPDATE_MODE_OPTIONS if value != MODE_ON_DEMAND
            )
            mode = str(
                next(
                    (value for value in periodic if value >= int(legacy)),
                    periodic[-1],
                )
            )
    if mode == MODE_ON_DEMAND:
        return None
    return int(mode)
