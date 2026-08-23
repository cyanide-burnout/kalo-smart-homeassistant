"""Constants for the KALO Smart / beyonnex "Homer" tenant cloud API.

All values were established by reverse engineering the KALO Smart app for
interoperability.  Confidence tags are preserved throughout.
"""

from __future__ import annotations

# --- Identity (CONFIRMED) --------------------------------------------------
COGNITO_REGION = "eu-central-1"
COGNITO_USER_POOL_ID = "eu-central-1_OQPAAY4lb"
# Public SPA app client — no client secret exists (CONFIRMED).
COGNITO_CLIENT_ID = "7r3k7jf5a5eg23cu275ha3vbi5"
COGNITO_IDP_URL = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/"

# --- REST bases (CONFIRMED, §4) -------------------------------------------
HOMER_BASE = "https://api.beyonnex.io/homer/"
RESIDENT_DATA_BASE = "https://api.beyonnex.io/resident-data/api/v1/"

# --- Headers the Angular AuthInterceptor sends (CONFIRMED, §5.6) ----------
# Kept configurable: KALO may start gating on a newer App-Version.
APP_VERSION = "1.7.3"
HEADER_APP_VERSION = "App-Version"

# --- Behaviour mirrored from the app -------------------------------------
# PollingService uses timer(0, 60000) (CONFIRMED, §11).
POLL_INTERVAL_SECONDS = 60
# HttpErrorInterceptor applies retry(1) to every request (CONFIRMED, §5.6).
DEFAULT_MAX_RETRIES = 1
RETRY_STATUS_CODES = (502, 503, 504)

DEFAULT_TIMEOUT = 30.0
# Refresh the access token this many seconds before its exp.  Capped at 20 % of
# the token's real lifetime by TokenSet.effective_margin, because this pool
# issues ~299 s access tokens rather than Cognito's 60 min default
# (observed live 2026-08-23; spec §5.7 listed the lifetime as UNKNOWN).
TOKEN_REFRESH_MARGIN_SECONDS = 120
OBSERVED_ACCESS_TOKEN_LIFETIME_SECONDS = 299

# --- Enums seen in the client (CONFIRMED, §8) -----------------------------
DEVICE_TYPE_THERMOSTAT = "SMART_RADIATOR_THERMOSTAT"

DEVICE_TYPES = (
    "SMART_RADIATOR_THERMOSTAT",
    "HEAT_COST_ALLOCATOR",
    "HEAT_ENERGY_METER",
    "COLD_WATER_METER",
    "WARM_WATER_METER",
    "SMOKE_DETECTOR",
    "DIRECT_METER_GATEWAY",
    "LORAWAN_GATEWAY",
)

# Room.radiatorStatus — heat-level indicator, not a valve percentage.
# The spec documents these lowercase (from the app's icon switch), but the live
# API answers UPPERCASE ("OFF" observed 2026-08-23).  Compare case-insensitively.
RADIATOR_STATUSES = ("off", "lew", "warm", "hot")

# Room.usageType.  The first eight are CONFIRMED from the app's icon switch;
# CORRIDOR was returned by the live API and is absent from the app enum
# (observed 2026-08-23) — so do not treat this tuple as closed.
ROOM_USAGE_TYPES = (
    "BATHROOM",
    "LIVING_ROOM",
    "BEDROOM",
    "DINING_ROOM",
    "CHILDRENS_ROOM",
    "KITCHEN",
    "OFFICE",
    "OTHER",
    "CORRIDOR",
)

# Room.manualModeSwitchBack.switchBackMode — undocumented field seen live.
# Only the INFINITE value has been observed; others are UNKNOWN.
MANUAL_MODE_SWITCH_BACK_INFINITE = "MANUAL_MODE_SWITCH_BACK_MODE_INFINITE"

SCHEDULE_DAYS = (
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY",
)
# MAX_ALLOWED_TRANSITIONS = 6 / "DO NOT CHANGE" in the app (CONFIRMED, §8).
MAX_SCHEDULE_TRANSITIONS_PER_DAY = 6

# Only "OFF" is ever emitted by the app; other modes are UNKNOWN (§10).
OPERATIONAL_MODE_OFF = "OFF"
