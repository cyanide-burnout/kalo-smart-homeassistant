"""AWS Cognito authentication for KALO Smart.

The pool authenticates with **USER_SRP_AUTH**.  This module performs that SRP
handshake directly against the public Cognito IdP JSON API, so no heavyweight
AWS SDK is needed.

Unauthenticated ``InitiateAuth`` / ``RespondToAuthChallenge`` calls need no
SigV4 signing, and the app client is a public SPA client with **no client
secret** (CONFIRMED) — so plain ``httpx`` POSTs are sufficient.

The password never leaves this process: only the SRP proof does.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import secrets
from dataclasses import dataclass
from typing import Any

import httpx

from .const import (
    APP_VERSION,
    COGNITO_CLIENT_ID,
    COGNITO_IDP_URL,
    COGNITO_USER_POOL_ID,
    DEFAULT_TIMEOUT,
    TOKEN_REFRESH_MARGIN_SECONDS,
)
from .exceptions import AuthenticationError, ChallengeRequired, ProtocolError

_LOGGER = logging.getLogger(__name__)

# RFC 5054 / SRP-6a 3072-bit group used by AWS Cognito.
_N_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
    "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
    "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
    "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
    "9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718"
    "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33"
    "A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864"
    "D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E2"
    "08E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF"
)
_N = int(_N_HEX, 16)
_G = 2
_INFO_BITS = b"Caldera Derived Key"

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


# --------------------------------------------------------------------------
# SRP helpers (pure functions, no I/O)
# --------------------------------------------------------------------------
def _hash_sha256(data: bytes) -> str:
    """SHA-256 hex digest, left-padded to 64 chars (Cognito convention)."""
    digest = hashlib.sha256(data).hexdigest()
    return digest.rjust(64, "0")


def _pad_hex(value: int | str) -> str:
    """AWS' ``PAD``: even-length hex, prefixed with 00 if the top bit is set."""
    hex_str = format(value, "x") if isinstance(value, int) else value
    if len(hex_str) % 2 == 1:
        hex_str = "0" + hex_str
    elif hex_str[0] in "89abcdefABCDEF":
        hex_str = "00" + hex_str
    return hex_str


def _hex_hash(hex_str: str) -> str:
    return _hash_sha256(bytes.fromhex(hex_str))


def _compute_hkdf(ikm: bytes, salt: bytes) -> bytes:
    """Single-block HKDF-SHA256 as used by Cognito (16-byte output)."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, _INFO_BITS + b"\x01", hashlib.sha256).digest()[:16]


def _cognito_timestamp(now: dt.datetime | None = None) -> str:
    """``Sun Aug 23 11:27:00 UTC 2026`` — day-of-month is *not* zero padded.

    Built without ``strftime`` day/month names so the result is locale-proof.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    return (
        f"{_WEEKDAYS[now.weekday()]} {_MONTHS[now.month - 1]} {now.day} "
        f"{now:%H:%M:%S} UTC {now.year}"
    )


def _pool_name(user_pool_id: str) -> str:
    """``eu-central-1_OQPAAY4lb`` -> ``OQPAAY4lb`` (used in the SRP hash)."""
    return user_pool_id.split("_", 1)[1] if "_" in user_pool_id else user_pool_id


@dataclass(slots=True)
class _SrpState:
    small_a: int
    large_a: int


def _new_srp_state() -> _SrpState:
    while True:
        small_a = int(binascii.hexlify(secrets.token_bytes(128)), 16) % _N
        large_a = pow(_G, small_a, _N)
        if large_a % _N != 0:
            return _SrpState(small_a=small_a, large_a=large_a)


def _password_claim(
    *,
    state: _SrpState,
    username_for_srp: str,
    password: str,
    salt_hex: str,
    srp_b_hex: str,
    secret_block_b64: str,
    pool_name: str,
    timestamp: str,
) -> str:
    """Compute the base64 ``PASSWORD_CLAIM_SIGNATURE`` for PASSWORD_VERIFIER."""
    srp_b = int(srp_b_hex, 16)
    if srp_b % _N == 0:
        raise ProtocolError("Cognito returned an invalid SRP_B (B mod N == 0)")

    u = int(_hex_hash(_pad_hex(state.large_a) + _pad_hex(srp_b)), 16)
    if u == 0:
        raise ProtocolError("Cognito SRP handshake produced u == 0")

    k = int(_hex_hash(_pad_hex(_N_HEX) + _pad_hex(format(_G, "x"))), 16)
    username_password_hash = _hash_sha256(f"{pool_name}{username_for_srp}:{password}".encode())
    x = int(_hex_hash(_pad_hex(salt_hex) + username_password_hash), 16)

    s = pow(srp_b - k * pow(_G, x, _N), state.small_a + u * x, _N)
    hkdf = _compute_hkdf(
        bytes.fromhex(_pad_hex(s)),
        bytes.fromhex(_pad_hex(u)),
    )

    message = (
        pool_name.encode()
        + username_for_srp.encode()
        + base64.b64decode(secret_block_b64)
        + timestamp.encode()
    )
    return base64.b64encode(hmac.new(hkdf, message, hashlib.sha256).digest()).decode()


# --------------------------------------------------------------------------
# Tokens
# --------------------------------------------------------------------------
def _jwt_exp(token: str) -> float | None:
    """Read ``exp`` from a JWT payload without verifying the signature.

    Only used to schedule refreshes; the server remains the authority.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except Exception:  # noqa: BLE001 — malformed token: just skip the hint
        return None
    exp = claims.get("exp")
    return float(exp) if isinstance(exp, (int, float)) else None


def redact_token(token: str | None, keep: int = 6) -> str:
    """``eyJraWQ...<redacted>`` — safe for logs (task §10)."""
    if not token:
        return "<none>"
    return f"{token[:keep]}...<redacted len={len(token)}>"


@dataclass(slots=True)
class TokenSet:
    """A Cognito session.  Never log these values directly."""

    access_token: str
    id_token: str | None = None
    refresh_token: str | None = None
    token_type: str = "Bearer"
    expires_at: float | None = None   # epoch seconds, from the JWT `exp`
    issued_at: float | None = None    # when this client received the token

    @classmethod
    def from_auth_result(cls, result: dict[str, Any], *, previous: "TokenSet | None" = None) -> "TokenSet":
        access_token = result.get("AccessToken")
        if not access_token:
            raise ProtocolError("Cognito AuthenticationResult contained no AccessToken")
        # REFRESH_TOKEN_AUTH does not return a new refresh token.
        refresh_token = result.get("RefreshToken") or (previous.refresh_token if previous else None)
        expires_at = _jwt_exp(access_token)
        if expires_at is None and isinstance(result.get("ExpiresIn"), (int, float)):
            expires_at = _now() + float(result["ExpiresIn"])
        return cls(
            access_token=access_token,
            id_token=result.get("IdToken"),
            refresh_token=refresh_token,
            token_type=result.get("TokenType") or "Bearer",
            expires_at=expires_at,
            issued_at=_now(),
        )

    @property
    def lifetime(self) -> float | None:
        """Total validity of this token, when both ends are known."""
        if self.expires_at is None or self.issued_at is None:
            return None
        return self.expires_at - self.issued_at

    def effective_margin(self, margin: float = TOKEN_REFRESH_MARGIN_SECONDS) -> float:
        """Clamp the refresh margin so it stays a fraction of the lifetime.

        Live observation (2026-08-23): this pool issues access tokens with a
        lifetime of **~299 s**, not the 60 min Cognito default that spec §5.7
        assumed.  A flat 120 s margin would burn 40 % of every token and force a
        refresh every other request, so the margin is capped at 20 % of the
        actual lifetime (floor 30 s) whenever the lifetime is known.
        """
        lifetime = self.lifetime
        if lifetime is None or lifetime <= 0:
            return margin
        return min(margin, max(30.0, lifetime * 0.2))

    def is_expired(self, margin: float = TOKEN_REFRESH_MARGIN_SECONDS) -> bool:
        """True if the access token is gone or too close to expiry to use."""
        if self.expires_at is None:
            return False  # no hint available: rely on 401 handling instead
        return _now() >= self.expires_at - self.effective_margin(margin)

    @property
    def expires_in(self) -> float | None:
        return None if self.expires_at is None else self.expires_at - _now()

    def __repr__(self) -> str:  # pragma: no cover - defensive, keeps logs clean
        return (
            f"TokenSet(access_token={redact_token(self.access_token)}, "
            f"refresh_token={redact_token(self.refresh_token)}, "
            f"expires_in={self.expires_in})"
        )


def _now() -> float:
    return dt.datetime.now(dt.timezone.utc).timestamp()


# --------------------------------------------------------------------------
# Auth client
# --------------------------------------------------------------------------
class CognitoSrpAuth:
    """Async USER_SRP_AUTH login + refresh against the KALO Cognito pool.

    The SRP maths is CPU-bound but tiny; it is still pushed to a worker thread
    so the client stays friendly to an event loop (Home Assistant).
    """

    def __init__(
        self,
        email: str,
        password: str | None = None,
        *,
        http: httpx.AsyncClient | None = None,
        user_pool_id: str = COGNITO_USER_POOL_ID,
        client_id: str = COGNITO_CLIENT_ID,
        idp_url: str = COGNITO_IDP_URL,
        tokens: TokenSet | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.email = email
        self._password = password
        self.user_pool_id = user_pool_id
        self.client_id = client_id
        self.idp_url = idp_url
        self.tokens = tokens
        self._timeout = timeout
        self._http = http
        self._own_http = http is None
        self._lock = asyncio.Lock()

    # -- lifecycle ---------------------------------------------------------
    async def aclose(self) -> None:
        if self._own_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self._timeout)
            self._own_http = True
        return self._http

    # -- Cognito wire ------------------------------------------------------
    async def _cognito_call(self, target: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{target}",
            "X-Amz-User-Agent": f"kalo-smart-client (App-Version {APP_VERSION})",
        }
        try:
            response = await self._client().post(self.idp_url, headers=headers, json=payload)
        except httpx.TransportError as err:
            # No answer of Cognito at all (no network yet at boot, a timeout): without a code it is
            # transient everywhere, a retry of the setup and of the update, never a reauthentication
            raise AuthenticationError(f"Cognito {target} unreachable: {err}") from err
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            code = str(data.get("__type") or "").rsplit("#", 1)[-1]
            message = data.get("message") or response.text[:300]
            _LOGGER.debug("Cognito %s failed: HTTP %s %s", target, response.status_code, code)
            raise AuthenticationError(f"Cognito {target} failed ({code or response.status_code}): {message}", code=code)
        if not isinstance(data, dict):
            raise ProtocolError(f"Cognito {target} returned a non-object body")
        return data

    # -- public API --------------------------------------------------------
    async def async_login(self) -> TokenSet:
        """Perform USER_SRP_AUTH and store the resulting tokens."""
        if not self._password:
            raise AuthenticationError("No password available for SRP login")

        state = await asyncio.to_thread(_new_srp_state)
        init = await self._cognito_call(
            "InitiateAuth",
            {
                "AuthFlow": "USER_SRP_AUTH",
                "ClientId": self.client_id,
                "AuthParameters": {
                    "USERNAME": self.email,
                    "SRP_A": format(state.large_a, "x"),
                },
            },
        )

        challenge = init.get("ChallengeName")
        if challenge != "PASSWORD_VERIFIER":
            if challenge:
                raise ChallengeRequired(challenge, init.get("ChallengeParameters"))
            raise ProtocolError("Cognito InitiateAuth returned no PASSWORD_VERIFIER challenge")

        params = init.get("ChallengeParameters") or {}
        missing = [k for k in ("SALT", "SRP_B", "SECRET_BLOCK") if not params.get(k)]
        if missing:
            raise ProtocolError(f"Cognito PASSWORD_VERIFIER challenge missing {missing}")

        username_for_srp = params.get("USER_ID_FOR_SRP") or self.email
        timestamp = _cognito_timestamp()
        signature = await asyncio.to_thread(
            _password_claim,
            state=state,
            username_for_srp=username_for_srp,
            password=self._password,
            salt_hex=params["SALT"],
            srp_b_hex=params["SRP_B"],
            secret_block_b64=params["SECRET_BLOCK"],
            pool_name=_pool_name(self.user_pool_id),
            timestamp=timestamp,
        )

        result = await self._cognito_call(
            "RespondToAuthChallenge",
            {
                "ChallengeName": "PASSWORD_VERIFIER",
                "ClientId": self.client_id,
                "ChallengeResponses": {
                    "USERNAME": params.get("USERNAME") or username_for_srp,
                    "PASSWORD_CLAIM_SECRET_BLOCK": params["SECRET_BLOCK"],
                    "PASSWORD_CLAIM_SIGNATURE": signature,
                    "TIMESTAMP": timestamp,
                },
            },
        )

        next_challenge = result.get("ChallengeName")
        if next_challenge:
            raise ChallengeRequired(next_challenge, result.get("ChallengeParameters"))

        auth_result = result.get("AuthenticationResult")
        if not isinstance(auth_result, dict):
            raise ProtocolError("Cognito RespondToAuthChallenge returned no AuthenticationResult")

        self.tokens = TokenSet.from_auth_result(auth_result, previous=self.tokens)
        _LOGGER.debug(
            "Cognito SRP login OK (access=%s, expires_in=%s)",
            redact_token(self.tokens.access_token),
            self.tokens.expires_in,
        )
        return self.tokens

    async def async_refresh(self) -> TokenSet:
        """Refresh with REFRESH_TOKEN_AUTH; fall back to a full SRP login."""
        refresh_token = self.tokens.refresh_token if self.tokens else None
        if not refresh_token:
            _LOGGER.debug("No refresh token stored; performing a full SRP login")
            return await self.async_login()

        try:
            result = await self._cognito_call(
                "InitiateAuth",
                {
                    "AuthFlow": "REFRESH_TOKEN_AUTH",
                    "ClientId": self.client_id,
                    "AuthParameters": {"REFRESH_TOKEN": refresh_token},
                },
            )
        except AuthenticationError:
            if not self._password:
                raise
            _LOGGER.debug("Refresh rejected; retrying with a full SRP login")
            return await self.async_login()

        auth_result = result.get("AuthenticationResult")
        if not isinstance(auth_result, dict):
            raise ProtocolError("Cognito refresh returned no AuthenticationResult")
        self.tokens = TokenSet.from_auth_result(auth_result, previous=self.tokens)
        _LOGGER.debug("Cognito token refreshed (expires_in=%s)", self.tokens.expires_in)
        return self.tokens

    async def async_get_access_token(self, *, force_refresh: bool = False) -> str:
        """Return a usable **access** token, refreshing/logging in as needed.

        The app uses the Access token (not the ID token) as the REST Bearer
        (CONFIRMED, spec §5.6).
        """
        async with self._lock:
            if force_refresh and self.tokens is not None:
                await self.async_refresh()
            elif self.tokens is None:
                await self.async_login()
            elif self.tokens.is_expired():
                await self.async_refresh()
            assert self.tokens is not None
            return self.tokens.access_token

    @property
    def expires_at(self) -> float | None:
        return self.tokens.expires_at if self.tokens else None

    @classmethod
    def from_env(cls, **kwargs: Any) -> "CognitoSrpAuth":
        """Build from ``KALO_EMAIL`` / ``KALO_PASSWORD``."""
        email = os.environ.get("KALO_EMAIL")
        password = os.environ.get("KALO_PASSWORD")
        if not email or not password:
            raise AuthenticationError("KALO_EMAIL and KALO_PASSWORD must be set in the environment")
        return cls(email, password, **kwargs)
