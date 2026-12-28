"""Pure (Home Assistant independent) logic for the belief_shadow integration.

This module must never import Home Assistant.  It contains:

* Ed25519 signature *verification* over the sender's payload_json bytes
  (stdlib only; no re-serialisation, so number formatting cannot drift),
* validation of a signed belief-update envelope sent by the add-on,
* freshness judgement (stale beliefs become unavailable, never held),
* config-flow input validation / public-key fingerprint formatting,
* the entity specification table (design doc section 3).

Shadow-mode invariant: nothing in this package registers a service, calls a
service, operates another entity, or talks to the network.  The only inbound
path is the HTTP view in ``__init__.py`` which accepts signed updates from
127.0.0.1; this module only decides whether such an update is acceptable.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence

# ---------------------------------------------------------------------------
# Constants (mirrored in const.py for the HA-facing modules)
# ---------------------------------------------------------------------------

DOMAIN = "belief_shadow"
DEVICE_NAME = "Belief Shadow (phantom)"
DEFAULT_HA_PORT = 8123
ZONES: tuple[str, ...] = ("balcony", "window")
DECISIONS: tuple[str, ...] = ("present", "absent", "suspect", "abstain")
INTERVAL_KIND = "scenario_envelope"
PAYLOAD_VERSION = 1

# Freshness: entities go unavailable once the last *accepted* update is more
# than this old (design doc section 3, item 3).  Exactly at the boundary the
# belief is still shown; strictly beyond it, it is not.
MAX_BELIEF_AGE = timedelta(minutes=2)

# Tick sanity: the add-on ticks once a minute.  A tick far in the future
# indicates clock skew (design doc section 6 uses 60 s as the skew example);
# a tick older than the freshness window must not resurrect a stale belief
# as if it were current.
MAX_TICK_FUTURE_SKEW = timedelta(seconds=60)
MAX_TICK_AGE = timedelta(seconds=120)

MAX_PAYLOAD_JSON_BYTES = 65536
PUBLIC_KEY_BYTES = 32
SIGNATURE_BYTES = 64

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")


class BeliefValidationError(ValueError):
    """Raised when an envelope / payload / config input is not acceptable.

    ``code`` is a stable machine-readable reason; the HTTP view returns it
    without echoing payload contents back to the caller.
    """

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


# ---------------------------------------------------------------------------
# base64url helpers
# ---------------------------------------------------------------------------


def b64url_decode_strict(value: Any, *, code: str = "invalid_base64url") -> bytes:
    """Decode base64url strictly (canonical, no whitespace, no std alphabet)."""
    if not isinstance(value, str) or not value:
        raise BeliefValidationError(code, "expected a non-empty base64url string")
    if not _B64URL_RE.match(value):
        raise BeliefValidationError(code, "not base64url")
    unpadded = value.rstrip("=")
    if len(unpadded) % 4 == 1:
        raise BeliefValidationError(code, "invalid base64url length")
    padded = unpadded + "=" * (-len(unpadded) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError) as err:
        raise BeliefValidationError(code, "base64url decode failed") from err
    # Reject non-canonical encodings (e.g. unused trailing bits set).
    if base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") != unpadded:
        raise BeliefValidationError(code, "non-canonical base64url")
    return decoded


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def parse_public_key(value: Any) -> bytes:
    """Validate a config-flow / envelope public key: base64url, 32 bytes."""
    raw = b64url_decode_strict(value, code="invalid_public_key")
    if len(raw) != PUBLIC_KEY_BYTES:
        raise BeliefValidationError(
            "invalid_public_key",
            f"public key must be {PUBLIC_KEY_BYTES} bytes, got {len(raw)}",
        )
    return raw


def format_fingerprint(public_key: bytes) -> str:
    """SHA-256 of the public key, hex, grouped for human comparison.

    Groups of 4 hex digits separated by spaces, 8 groups per line, e.g.::

        abcd 1234 ... (8 groups)
        ... (8 groups)
    """
    if len(public_key) != PUBLIC_KEY_BYTES:
        raise BeliefValidationError("invalid_public_key", "public key must be 32 bytes")
    digest = hashlib.sha256(public_key).hexdigest()
    groups = [digest[i : i + 4] for i in range(0, len(digest), 4)]
    lines = [" ".join(groups[i : i + 8]) for i in range(0, len(groups), 8)]
    return "\n".join(lines)


def validate_ha_port(value: Any) -> int:
    """Validate the HA HTTP port recorded at pairing (config-flow input).

    The add-on POSTs signed updates to http://127.0.0.1:<ha_port>/belief;
    the integration itself listens on HA's own HTTP server, so this value
    is pairing metadata that must match the add-on's ha_port option.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        # Config flow numeric selectors may hand back floats in some HA
        # versions; accept integral floats, reject everything else.
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        else:
            raise BeliefValidationError("invalid_port", "port must be an integer")
    if not 1024 <= value <= 65535:
        raise BeliefValidationError("invalid_port", "port must be between 1024 and 65535")
    return value


def validate_config_input(public_key_b64: Any, ha_port: Any) -> dict[str, Any]:
    """Pure config-flow validation. Returns the data to store in the entry."""
    raw_key = parse_public_key(public_key_b64)
    port = validate_ha_port(ha_port)
    return {
        "consumer_public_key": b64url_encode(raw_key),
        "ha_port": port,
        "fingerprint": format_fingerprint(raw_key),
    }


# ---------------------------------------------------------------------------
# Canonical JSON + Ed25519 verification (verify only, stdlib only)
# ---------------------------------------------------------------------------


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    """Canonical JSON: sorted keys, no separators, UTF-8.

    This is the encoding the add-on's Python engine uses to produce the
    ``payload_json`` string it signs.  Verification never re-encodes; it
    checks the signature over the received string bytes.
    """
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


# Ed25519 field / curve parameters (RFC 8032 section 5.1).
_Q = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)  # sqrt(-1) mod q
_BY = (4 * pow(5, _Q - 2, _Q)) % _Q


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 5) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * _I) % _Q
    if (x * x - xx) % _Q != 0:
        raise BeliefValidationError("invalid_point", "point is not on the curve")
    return x


_BX = _xrecover(_BY)
if _BX % 2 != 0:  # base point has even x in RFC 8032 encoding
    _BX = _Q - _BX

# Extended twisted-Edwards coordinates (a = -1): (X, Y, Z, T), x=X/Z, y=Y/Z.
_Point = tuple[int, int, int, int]
_IDENTITY: _Point = (0, 1, 1, 0)
_BASE: _Point = (_BX, _BY, 1, (_BX * _BY) % _Q)


def _point_add(p: _Point, q: _Point) -> _Point:
    # add-2008-hwcd formulas for a = -1.
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _Q
    b = (y1 + x1) * (y2 + x2) % _Q
    c = 2 * _D * t1 * t2 % _Q
    d = 2 * z1 * z2 % _Q
    e = (b - a) % _Q
    f = (d - c) % _Q
    g = (d + c) % _Q
    h = (b + a) % _Q
    return (e * f % _Q, g * h % _Q, f * g % _Q, e * h % _Q)


def _point_double(p: _Point) -> _Point:
    # dbl-2008-hwcd formulas for a = -1.
    x1, y1, z1, _t1 = p
    a = x1 * x1 % _Q
    b = y1 * y1 % _Q
    c = 2 * z1 * z1 % _Q
    d = (-a) % _Q
    e = ((x1 + y1) * (x1 + y1) - a - b) % _Q
    g = (d + b) % _Q
    f = (g - c) % _Q
    h = (d - b) % _Q
    return (e * f % _Q, g * h % _Q, f * g % _Q, e * h % _Q)


def _scalar_mult(scalar: int, point: _Point) -> _Point:
    result = _IDENTITY
    addend = point
    while scalar > 0:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_double(addend)
        scalar >>= 1
    return result


def _points_equal(p: _Point, q: _Point) -> bool:
    return (p[0] * q[2] - q[0] * p[2]) % _Q == 0 and (
        p[1] * q[2] - q[1] * p[2]
    ) % _Q == 0


def _decode_point(encoded: bytes) -> _Point:
    if len(encoded) != 32:
        raise BeliefValidationError("invalid_point", "encoded point must be 32 bytes")
    bits = int.from_bytes(encoded, "little")
    sign = (bits >> 255) & 1
    y = bits & ((1 << 255) - 1)
    if y >= _Q:
        raise BeliefValidationError("invalid_point", "non-canonical y coordinate")
    x = _xrecover(y)
    if x == 0 and sign == 1:
        # RFC 8032: x = 0 with the sign bit set is not a valid encoding.
        raise BeliefValidationError("invalid_point", "invalid sign bit for x = 0")
    if x % 2 != sign:
        x = _Q - x
    # On-curve check: -x^2 + y^2 = 1 + d x^2 y^2 (mod q).
    if (-x * x + y * y - 1 - _D * x * x * y * y) % _Q != 0:
        raise BeliefValidationError("invalid_point", "point is not on the curve")
    return (x, y, 1, (x * y) % _Q)


def _is_small_order(point: _Point) -> bool:
    # [8]P == identity means P lies in the small-order subgroup.
    return _points_equal(_scalar_mult(8, point), _IDENTITY)


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify an Ed25519 signature.  Returns False instead of raising.

    Pure-Python, verify-only, stdlib ``hashlib`` for SHA-512.  Rejects
    non-canonical / off-curve / small-order points and S >= L, and checks
    the RFC 8032 equation [S]B = R + [H(R || A || M)]A.
    """
    try:
        if len(public_key) != PUBLIC_KEY_BYTES or len(signature) != SIGNATURE_BYTES:
            return False
        r_encoded = signature[:32]
        s = int.from_bytes(signature[32:], "little")
        if s >= _L:
            return False
        a_point = _decode_point(public_key)
        r_point = _decode_point(r_encoded)
        if _is_small_order(a_point) or _is_small_order(r_point):
            return False
        k = (
            int.from_bytes(
                hashlib.sha512(r_encoded + public_key + message).digest(), "little"
            )
            % _L
        )
        left = _scalar_mult(s, _BASE)
        right = _point_add(r_point, _scalar_mult(k, a_point))
        return _points_equal(left, right)
    except (BeliefValidationError, ValueError, OverflowError):
        return False


# ---------------------------------------------------------------------------
# Payload validation
# ---------------------------------------------------------------------------


def parse_iso8601_utc(value: Any, *, code: str = "invalid_timestamp") -> datetime:
    """Parse an ISO-8601 timestamp that must carry a timezone; return UTC."""
    if not isinstance(value, str) or not value:
        raise BeliefValidationError(code, "expected an ISO-8601 string")
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as err:
        raise BeliefValidationError(code, f"unparseable timestamp: {value!r}") from err
    if parsed.tzinfo is None:
        raise BeliefValidationError(code, "timestamp must carry a timezone")
    return parsed.astimezone(timezone.utc)


def _require_str(value: Any, code: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise BeliefValidationError(code, "expected a non-empty string")
    return value


def _validate_interval(value: Any, code: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise BeliefValidationError(code, "interval must be [lower, upper]")
    lower, upper = value
    for bound in (lower, upper):
        if isinstance(bound, bool) or not isinstance(bound, (int, float)):
            raise BeliefValidationError(code, "interval bounds must be numbers")
        if not math.isfinite(float(bound)):
            raise BeliefValidationError(code, "interval bounds must be finite")
    lower_f, upper_f = float(lower), float(upper)
    if not (0.0 <= lower_f <= 1.0 and 0.0 <= upper_f <= 1.0):
        raise BeliefValidationError(code, "interval bounds must lie in [0, 1]")
    if lower_f > upper_f:
        raise BeliefValidationError(code, "interval lower bound exceeds upper bound")
    return [lower_f, upper_f]


def validate_zone_belief(zone: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BeliefValidationError("invalid_zone", f"zone {zone!r} must be an object")
    decision = value.get("decision")
    if decision not in DECISIONS:
        raise BeliefValidationError(
            "invalid_decision", f"zone {zone!r} decision must be one of {DECISIONS}"
        )
    suspect = value.get("suspect")
    if not isinstance(suspect, bool):
        raise BeliefValidationError("invalid_suspect", f"zone {zone!r} suspect must be bool")
    fault_probs_raw = value.get("fault_probs")
    if not isinstance(fault_probs_raw, Mapping):
        raise BeliefValidationError(
            "invalid_fault_probs", f"zone {zone!r} fault_probs must be an object"
        )
    fault_probs = {
        _require_str(name, "invalid_fault_probs"): _validate_interval(
            interval, "invalid_fault_probs"
        )
        for name, interval in fault_probs_raw.items()
    }
    return {
        "room": _validate_interval(value.get("room"), "invalid_interval"),
        "target": _validate_interval(value.get("target"), "invalid_interval"),
        "ghost": _validate_interval(value.get("ghost"), "invalid_interval"),
        "misattribution": _validate_interval(
            value.get("misattribution"), "invalid_interval"
        ),
        "decision": decision,
        "suspect": suspect,
        "reason": _require_str(value.get("reason"), "invalid_reason", allow_empty=True),
        "fault_probs": fault_probs,
    }


def validate_payload(payload: Any) -> dict[str, Any]:
    """Validate the payload contract; returns a normalised copy.

    Extra fields are tolerated (they are covered by the signature) but only
    the contracted fields are carried into entity state.
    """
    if not isinstance(payload, Mapping):
        raise BeliefValidationError("invalid_payload", "payload must be an object")
    if payload.get("version") != PAYLOAD_VERSION or isinstance(
        payload.get("version"), bool
    ):
        raise BeliefValidationError("unsupported_version", "payload version must be 1")
    seq = payload.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise BeliefValidationError("invalid_seq", "seq must be a non-negative integer")
    tick_utc = parse_iso8601_utc(payload.get("tick_utc"), code="invalid_tick_utc")

    health = payload.get("health")
    if not isinstance(health, Mapping):
        raise BeliefValidationError("invalid_health", "health must be an object")
    last_event_raw = health.get("last_event_utc")
    last_event_utc = (
        None
        if last_event_raw is None
        else parse_iso8601_utc(last_event_raw, code="invalid_health")
    )

    zones_raw = payload.get("zones")
    if not isinstance(zones_raw, Mapping):
        raise BeliefValidationError("invalid_zones", "zones must be an object")
    unknown = set(zones_raw) - set(ZONES)
    if unknown:
        raise BeliefValidationError(
            "unknown_zone", f"unknown zones: {sorted(str(z) for z in unknown)}"
        )
    missing = [zone for zone in ZONES if zone not in zones_raw]
    if missing:
        raise BeliefValidationError("missing_zone", f"missing zones: {missing}")

    return {
        "version": PAYLOAD_VERSION,
        "seq": seq,
        "tick_utc": tick_utc,
        "model_version": _require_str(payload.get("model_version"), "invalid_model_version"),
        "addon_version": _require_str(payload.get("addon_version"), "invalid_addon_version"),
        "health": {
            "subscription_state": _require_str(
                health.get("subscription_state"), "invalid_health"
            ),
            "last_event_utc": last_event_utc,
        },
        "zones": {zone: validate_zone_belief(zone, zones_raw[zone]) for zone in ZONES},
    }


# ---------------------------------------------------------------------------
# Envelope acceptance + store
# ---------------------------------------------------------------------------


@dataclass
class AcceptedBelief:
    payload: dict[str, Any]  # normalised payload from validate_payload
    received_utc: datetime

    @property
    def seq(self) -> int:
        return int(self.payload["seq"])

    @property
    def tick_utc(self) -> datetime:
        return self.payload["tick_utc"]  # type: ignore[return-value]


def is_fresh(
    last_accepted_utc: Optional[datetime],
    now: datetime,
    max_age: timedelta = MAX_BELIEF_AGE,
) -> bool:
    """True while the last accepted update is at most ``max_age`` old.

    Boundary: exactly ``max_age`` old is still fresh; anything older (the
    design's "2 minutes exceeded") is stale and entities go unavailable.
    A timestamp in the future (clock step) counts as fresh rather than
    flapping unavailable.
    """
    if last_accepted_utc is None:
        return False
    return now - last_accepted_utc <= max_age


@dataclass
class BeliefStore:
    """Holds the latest accepted belief; decides acceptance of new envelopes.

    Pure logic: callers pass ``now`` explicitly.  A rejected envelope never
    mutates the store, so a bad update cannot extend freshness.
    """

    expected_public_key: bytes
    last_seq: Optional[int] = None
    current: Optional[AcceptedBelief] = None
    # Kept for diagnostics/tests; bounded by construction (last error only).
    last_rejection_code: Optional[str] = field(default=None)

    def accept(self, envelope: Any, now: datetime) -> AcceptedBelief:
        try:
            accepted = self._accept(envelope, now)
        except BeliefValidationError as err:
            self.last_rejection_code = err.code
            raise
        self.current = accepted
        self.last_seq = accepted.seq
        self.last_rejection_code = None
        return accepted

    def _accept(self, envelope: Any, now: datetime) -> AcceptedBelief:
        if not isinstance(envelope, Mapping):
            raise BeliefValidationError("invalid_envelope", "envelope must be an object")
        payload_json = envelope.get("payload_json")
        if not isinstance(payload_json, str) or not payload_json:
            raise BeliefValidationError(
                "invalid_payload", "payload_json must be a non-empty string"
            )
        if len(payload_json.encode("utf-8")) > MAX_PAYLOAD_JSON_BYTES:
            raise BeliefValidationError("invalid_payload", "payload_json too large")

        presented_key = parse_public_key(envelope.get("consumer_public_key"))
        if not hmac.compare_digest(presented_key, self.expected_public_key):
            raise BeliefValidationError(
                "public_key_mismatch",
                "consumer_public_key does not match the paired key",
            )
        signature = b64url_decode_strict(
            envelope.get("signature"), code="invalid_signature"
        )
        if len(signature) != SIGNATURE_BYTES:
            raise BeliefValidationError(
                "invalid_signature", "signature must be 64 bytes"
            )
        # Verify over the exact bytes the sender signed.  Re-serialising the
        # parsed payload here would break on cross-language number
        # formatting (Python 1.0 vs JS 1), so the contract carries the
        # canonical JSON string itself.
        message = payload_json.encode("utf-8")
        if not ed25519_verify(self.expected_public_key, message, signature):
            raise BeliefValidationError("signature_mismatch", "signature check failed")

        try:
            payload = json.loads(payload_json)
        except ValueError as err:
            raise BeliefValidationError(
                "invalid_payload", "payload_json is not valid JSON"
            ) from err
        normalised = validate_payload(payload)

        if self.last_seq is not None and normalised["seq"] <= self.last_seq:
            raise BeliefValidationError(
                "seq_not_monotonic",
                f"seq {normalised['seq']} does not exceed last accepted {self.last_seq}",
            )
        tick_utc: datetime = normalised["tick_utc"]
        if tick_utc - now > MAX_TICK_FUTURE_SKEW:
            raise BeliefValidationError("tick_in_future", "tick_utc is too far ahead")
        if now - tick_utc > MAX_TICK_AGE:
            raise BeliefValidationError("tick_too_old", "tick_utc is too old")

        return AcceptedBelief(payload=normalised, received_utc=now)

    def fresh_belief(self, now: datetime) -> Optional[AcceptedBelief]:
        """The current belief if still fresh, else None (-> unavailable)."""
        if self.current is None:
            return None
        if not is_fresh(self.current.received_utc, now):
            return None
        return self.current


def is_loopback_peer(peer: Optional[str]) -> bool:
    """True only for 127.0.0.1 (the HTTP view's source check)."""
    return peer == "127.0.0.1"


# ---------------------------------------------------------------------------
# Entity specification (design doc section 3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EntitySpec:
    platform: str  # "sensor" | "binary_sensor"
    key: str  # stable internal key, also the unique_id suffix
    suggested_entity_id: str
    name: str
    zone: Optional[str]  # None for the global health entity
    kind: str  # room_lower | room_upper | ghost_lower | ghost_upper |
    #            suspect | decision | health

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}_{self.key}"


def entity_specs(zones: Sequence[str] = ZONES) -> list[EntitySpec]:
    """The full entity table.  Must stay in lock-step with design section 3."""
    specs: list[EntitySpec] = []
    for zone in zones:
        label = zone.replace("_", " ").title()
        specs.extend(
            [
                EntitySpec(
                    "sensor",
                    f"{zone}_room_lower",
                    f"sensor.belief_{zone}_room_lower",
                    f"Belief {label} Room Lower",
                    zone,
                    "room_lower",
                ),
                EntitySpec(
                    "sensor",
                    f"{zone}_room_upper",
                    f"sensor.belief_{zone}_room_upper",
                    f"Belief {label} Room Upper",
                    zone,
                    "room_upper",
                ),
                EntitySpec(
                    "sensor",
                    f"{zone}_ghost_lower",
                    f"sensor.belief_{zone}_ghost_lower",
                    f"Belief {label} Ghost Lower",
                    zone,
                    "ghost_lower",
                ),
                EntitySpec(
                    "sensor",
                    f"{zone}_ghost_upper",
                    f"sensor.belief_{zone}_ghost_upper",
                    f"Belief {label} Ghost Upper",
                    zone,
                    "ghost_upper",
                ),
                EntitySpec(
                    "binary_sensor",
                    f"{zone}_suspect",
                    f"binary_sensor.belief_{zone}_suspect",
                    f"Belief {label} Suspect",
                    zone,
                    "suspect",
                ),
                EntitySpec(
                    "sensor",
                    f"{zone}_decision",
                    f"sensor.belief_{zone}_decision",
                    f"Belief {label} Decision",
                    zone,
                    "decision",
                ),
            ]
        )
    specs.append(
        EntitySpec(
            "sensor",
            "shadow_health",
            "sensor.belief_shadow_health",
            "Belief Shadow Health",
            None,
            "health",
        )
    )
    return specs


def entity_value_and_attributes(
    spec: EntitySpec, belief: Optional[AcceptedBelief]
) -> tuple[Any, dict[str, Any]]:
    """Map a (fresh) belief to an entity's state value + attributes.

    Returns ``(None, {...})`` when there is no fresh belief; the HA layer
    renders that as unavailable and must not hold the last value.
    """
    base_attrs: dict[str, Any] = {
        "shadow": True,
        "interval_kind": INTERVAL_KIND,
    }
    if belief is None:
        return None, base_attrs

    payload = belief.payload
    updated_utc = belief.tick_utc.isoformat().replace("+00:00", "Z")
    attrs: dict[str, Any] = {
        **base_attrs,
        "model_version": payload["model_version"],
        "addon_version": payload["addon_version"],
        "updated_utc": updated_utc,
        "received_utc": belief.received_utc.isoformat().replace("+00:00", "Z"),
        "seq": payload["seq"],
    }

    if spec.kind == "health":
        health = payload["health"]
        last_event = health["last_event_utc"]
        attrs.update(
            {
                "subscription_state": health["subscription_state"],
                "last_event_utc": (
                    None
                    if last_event is None
                    else last_event.isoformat().replace("+00:00", "Z")
                ),
            }
        )
        return health["subscription_state"], attrs

    assert spec.zone is not None
    zone = payload["zones"][spec.zone]
    attrs.update(
        {
            "zone": spec.zone,
            "room_interval": list(zone["room"]),
            "target_interval": list(zone["target"]),
            "ghost_interval": list(zone["ghost"]),
            "misattribution_interval": list(zone["misattribution"]),
            "decision": zone["decision"],
            "suspect": zone["suspect"],
            "reason": zone["reason"],
            "fault_probs": {k: list(v) for k, v in zone["fault_probs"].items()},
        }
    )
    if spec.kind == "room_lower":
        return zone["room"][0], attrs
    if spec.kind == "room_upper":
        return zone["room"][1], attrs
    if spec.kind == "ghost_lower":
        return zone["ghost"][0], attrs
    if spec.kind == "ghost_upper":
        return zone["ghost"][1], attrs
    if spec.kind == "suspect":
        return bool(zone["suspect"]), attrs
    if spec.kind == "decision":
        return zone["decision"], attrs
    raise BeliefValidationError("unknown_entity_kind", spec.kind)
