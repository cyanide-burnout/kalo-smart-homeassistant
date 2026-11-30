"""Constants for the KALO Smart / beyonnex "Homer" tenant cloud API."""

from __future__ import annotations

# --- Identity -------------------------------------------------------------
COGNITO_REGION = "eu-central-1"
COGNITO_USER_POOL_ID = "eu-central-1_OQPAAY4lb"
# Public app client, no client secret.
COGNITO_CLIENT_ID = "7r3k7jf5a5eg23cu275ha3vbi5"
COGNITO_IDP_URL = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/"

# --- REST bases -----------------------------------------------------------
HOMER_BASE = "https://api.beyonnex.io/homer/"
RESIDENT_DATA_BASE = "https://api.beyonnex.io/resident-data/api/v1/"

# --- Request headers ------------------------------------------------------
# Kept configurable: KALO may start gating on a newer App-Version.
APP_VERSION = "1.7.3"
HEADER_APP_VERSION = "App-Version"

# --- Polling and retries --------------------------------------------------
# The shortest useful poll: the backend's own readings do not move faster.
POLL_INTERVAL_SECONDS = 60
# One retry, and only for transport failures and gateway errors.
DEFAULT_MAX_RETRIES = 1
RETRY_STATUS_CODES = (502, 503, 504)

DEFAULT_TIMEOUT = 30.0
# Refresh the access token this many seconds before its exp.  Capped at 20 % of
# the token's real lifetime by TokenSet.effective_margin, because this pool
# issues ~299 s access tokens rather than Cognito's 60 min default
# (observed live 2026-08-23).
TOKEN_REFRESH_MARGIN_SECONDS = 120
OBSERVED_ACCESS_TOKEN_LIFETIME_SECONDS = 299

# --- Device and mode values -----------------------------------------------
DEVICE_TYPE_THERMOSTAT = "SMART_RADIATOR_THERMOSTAT"

# The only operational mode this client writes.
OPERATIONAL_MODE_OFF = "OFF"

# Home-wide profiles: away puts every thermostat of the home into frost
# protection, schedule returns every room of the home to its weekly schedule.
PROFILE_AWAY = "PROFILE_APP_AWAY"
PROFILE_SCHEDULE = "PROFILE_APP_SCHEDULE"
