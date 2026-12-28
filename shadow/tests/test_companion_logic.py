"""Tests for the belief_shadow companion integration's pure logic.

Run without Home Assistant installed:

    python3 -m unittest discover -s shadow/tests -v
    # or: python3 shadow/tests/test_companion_logic.py

belief_state.py is loaded by file path so the package __init__ (which
imports Home Assistant) is never executed.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SHADOW_DIR = Path(__file__).resolve().parents[1]
INTEGRATION_DIR = (
    SHADOW_DIR / "companion" / "custom_components" / "belief_shadow"
)

_spec = importlib.util.spec_from_file_location(
    "belief_state", INTEGRATION_DIR / "belief_state.py"
)
assert _spec is not None and _spec.loader is not None
bs = importlib.util.module_from_spec(_spec)
sys.modules["belief_state"] = bs
_spec.loader.exec_module(bs)

NOW = datetime(2026, 12, 28, 3, 0, 0, tzinfo=timezone.utc)

# RFC 8032 section 7.1, TEST 1.
RFC_SEED = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
)
RFC_PUBLIC_KEY = bytes.fromhex(
    "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
)
RFC_SIGNATURE_EMPTY = bytes.fromhex(
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
    "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
)

OTHER_SEED = bytes(range(32))


def _encode_point(point) -> bytes:
    x, y, z, _t = point
    z_inv = pow(z, bs._Q - 2, bs._Q)
    affine_x = x * z_inv % bs._Q
    affine_y = y * z_inv % bs._Q
    encoded = bytearray(affine_y.to_bytes(32, "little"))
    if affine_x & 1:
        encoded[31] |= 0x80
    return bytes(encoded)


def sign(seed: bytes, message: bytes) -> tuple[bytes, bytes]:
    """Test-only Ed25519 signer; anchored to the RFC 8032 test vector."""
    digest = hashlib.sha512(seed).digest()
    a_bytes = bytearray(digest[:32])
    a_bytes[0] &= 248
    a_bytes[31] &= 63
    a_bytes[31] |= 64
    a = int.from_bytes(a_bytes, "little")
    public_key = _encode_point(bs._scalar_mult(a, bs._BASE))
    r = int.from_bytes(hashlib.sha512(digest[32:] + message).digest(), "little") % bs._L
    r_encoded = _encode_point(bs._scalar_mult(r, bs._BASE))
    k = int.from_bytes(
        hashlib.sha512(r_encoded + public_key + message).digest(), "little"
    )
    s = (r + k * a) % bs._L
    return public_key, r_encoded + s.to_bytes(32, "little")


def make_payload(seq: int = 1, tick: datetime = NOW) -> dict:
    zone = {
        "room": [0.10, 0.85],
        "target": [0.05, 0.70],
        "ghost": [0.02, 0.40],
        "misattribution": [0.00, 0.15],
        "decision": "abstain",
        "suspect": False,
        "reason": "target on, no corroboration",
        "fault_probs": {"ghost": [0.02, 0.40], "stuck_on": [0.00, 0.10]},
    }
    return {
        "version": 1,
        "seq": seq,
        "tick_utc": tick.isoformat().replace("+00:00", "Z"),
        "model_version": "phase1a-v1",
        "addon_version": "0.1.0",
        "health": {
            "subscription_state": "subscribed",
            "last_event_utc": "2026-12-28T02:59:30Z",
        },
        "zones": {"balcony": copy.deepcopy(zone), "window": copy.deepcopy(zone)},
    }


def make_envelope(payload: dict, seed: bytes = RFC_SEED) -> dict:
    payload_json = bs.canonical_json_bytes(payload).decode("utf-8")
    public_key, signature = sign(seed, payload_json.encode("utf-8"))
    return {
        "payload_json": payload_json,
        "signature": bs.b64url_encode(signature),
        "consumer_public_key": bs.b64url_encode(public_key),
    }


class Ed25519VerifyTest(unittest.TestCase):
    def test_rfc8032_vector(self) -> None:
        self.assertTrue(
            bs.ed25519_verify(RFC_PUBLIC_KEY, b"", RFC_SIGNATURE_EMPTY)
        )

    def test_test_signer_reproduces_rfc_vector(self) -> None:
        public_key, signature = sign(RFC_SEED, b"")
        self.assertEqual(public_key, RFC_PUBLIC_KEY)
        self.assertEqual(signature, RFC_SIGNATURE_EMPTY)

    def test_tampered_message_and_signature_rejected(self) -> None:
        self.assertFalse(
            bs.ed25519_verify(RFC_PUBLIC_KEY, b"x", RFC_SIGNATURE_EMPTY)
        )
        flipped = bytearray(RFC_SIGNATURE_EMPTY)
        flipped[10] ^= 1
        self.assertFalse(bs.ed25519_verify(RFC_PUBLIC_KEY, b"", bytes(flipped)))

    def test_wrong_key_rejected(self) -> None:
        other_public, _ = sign(OTHER_SEED, b"")
        self.assertFalse(
            bs.ed25519_verify(other_public, b"", RFC_SIGNATURE_EMPTY)
        )

    def test_s_out_of_range_and_small_order_key_rejected(self) -> None:
        bad_s = RFC_SIGNATURE_EMPTY[:32] + bs._L.to_bytes(32, "little")
        self.assertFalse(bs.ed25519_verify(RFC_PUBLIC_KEY, b"", bad_s))
        identity_key = b"\x01" + b"\x00" * 31  # y=1, x=0: small order
        self.assertFalse(bs.ed25519_verify(identity_key, b"", RFC_SIGNATURE_EMPTY))

    def test_bad_lengths_rejected(self) -> None:
        self.assertFalse(bs.ed25519_verify(b"\x00" * 31, b"", RFC_SIGNATURE_EMPTY))
        self.assertFalse(bs.ed25519_verify(RFC_PUBLIC_KEY, b"", b"\x00" * 63))


class CanonicalJsonTest(unittest.TestCase):
    def test_sorted_keys_no_separators_utf8(self) -> None:
        payload = {"b": 1, "a": {"d": "あ", "c": [0.5, True, None]}}
        self.assertEqual(
            bs.canonical_json_bytes(payload),
            '{"a":{"c":[0.5,true,null],"d":"あ"},"b":1}'.encode("utf-8"),
        )


class EnvelopeAcceptanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = bs.BeliefStore(expected_public_key=RFC_PUBLIC_KEY)

    def assert_rejected(self, envelope, code: str, now: datetime = NOW) -> None:
        with self.assertRaises(bs.BeliefValidationError) as ctx:
            self.store.accept(envelope, now)
        self.assertEqual(ctx.exception.code, code)

    def test_normal_acceptance(self) -> None:
        accepted = self.store.accept(make_envelope(make_payload(seq=7)), NOW)
        self.assertEqual(accepted.seq, 7)
        self.assertIs(self.store.fresh_belief(NOW), accepted)
        # A later seq is accepted too.
        self.store.accept(
            make_envelope(make_payload(seq=8, tick=NOW + timedelta(minutes=1))),
            NOW + timedelta(minutes=1),
        )
        self.assertEqual(self.store.last_seq, 8)

    def test_signature_mismatch(self) -> None:
        envelope = make_envelope(make_payload())
        envelope["payload_json"] = envelope["payload_json"].replace(
            '"room":[0.1,0.85]', '"room":[0.9,0.95]')
        self.assert_rejected(envelope, "signature_mismatch")
        self.assertIsNone(self.store.current)

    def test_public_key_mismatch(self) -> None:
        # Correctly signed, but by a key that is not the paired one.
        self.assert_rejected(
            make_envelope(make_payload(), seed=OTHER_SEED), "public_key_mismatch"
        )

    def test_seq_replay_and_retrograde(self) -> None:
        self.store.accept(make_envelope(make_payload(seq=5)), NOW)
        self.assert_rejected(make_envelope(make_payload(seq=5)), "seq_not_monotonic")
        self.assert_rejected(make_envelope(make_payload(seq=4)), "seq_not_monotonic")

    def test_old_and_future_tick(self) -> None:
        old = make_payload(tick=NOW - timedelta(seconds=121))
        self.assert_rejected(make_envelope(old), "tick_too_old")
        future = make_payload(tick=NOW + timedelta(seconds=61))
        self.assert_rejected(make_envelope(future), "tick_in_future")
        # Boundary values are accepted.
        edge = make_payload(tick=NOW - timedelta(seconds=120))
        self.store.accept(make_envelope(edge), NOW)

    def test_interval_out_of_range_and_inverted(self) -> None:
        for bad in ([-0.1, 0.5], [0.5, 1.1], [0.8, 0.2], [0.5], ["0.5", 0.6],
                    [True, 0.6], [float("nan"), 0.6]):
            payload = make_payload()
            payload["zones"]["window"]["ghost"] = bad
            # NaN cannot be canonical-JSON encoded; sign a placeholder then
            # swap it in is impossible, so that case fails earlier by design.
            if bad and isinstance(bad[0], float) and bad[0] != bad[0]:
                with self.assertRaises(ValueError):
                    bs.canonical_json_bytes(payload)
                continue
            self.assert_rejected(make_envelope(payload), "invalid_interval")

    def test_fault_probs_interval_validated(self) -> None:
        payload = make_payload()
        payload["zones"]["balcony"]["fault_probs"] = {"ghost": [0.9, 0.1]}
        self.assert_rejected(make_envelope(payload), "invalid_fault_probs")

    def test_contract_violations(self) -> None:
        cases = []

        payload = make_payload()
        payload["version"] = 2
        cases.append((payload, "unsupported_version"))

        payload = make_payload()
        payload["seq"] = True
        cases.append((payload, "invalid_seq"))

        payload = make_payload()
        payload["zones"]["balcony"]["decision"] = "maybe"
        cases.append((payload, "invalid_decision"))

        payload = make_payload()
        payload["zones"]["balcony"]["suspect"] = "no"
        cases.append((payload, "invalid_suspect"))

        payload = make_payload()
        del payload["zones"]["window"]
        cases.append((payload, "missing_zone"))

        payload = make_payload()
        payload["zones"]["kitchen"] = copy.deepcopy(payload["zones"]["window"])
        cases.append((payload, "unknown_zone"))

        payload = make_payload()
        payload["tick_utc"] = "2026-12-28T03:00:00"  # no timezone
        cases.append((payload, "invalid_tick_utc"))

        payload = make_payload()
        payload["health"]["last_event_utc"] = "not-a-time"
        cases.append((payload, "invalid_health"))

        for payload, code in cases:
            with self.subTest(code=code):
                self.assert_rejected(make_envelope(payload), code)

    def test_health_last_event_null_accepted(self) -> None:
        payload = make_payload()
        payload["health"]["last_event_utc"] = None
        accepted = self.store.accept(make_envelope(payload), NOW)
        self.assertIsNone(accepted.payload["health"]["last_event_utc"])

    def test_rejected_envelope_does_not_extend_freshness(self) -> None:
        self.store.accept(make_envelope(make_payload(seq=1)), NOW)
        bad = make_envelope(make_payload(seq=2, tick=NOW + timedelta(seconds=100)))
        bad["payload_json"] = bad["payload_json"].replace(
            "phase1a-v1", "tampered")
        self.assert_rejected(
            bad, "signature_mismatch", now=NOW + timedelta(seconds=100)
        )
        self.assertIsNone(self.store.fresh_belief(NOW + timedelta(seconds=121)))


class FreshnessTest(unittest.TestCase):
    def test_two_minute_boundary(self) -> None:
        self.assertFalse(bs.is_fresh(None, NOW))
        self.assertTrue(bs.is_fresh(NOW, NOW))
        self.assertTrue(bs.is_fresh(NOW, NOW + timedelta(seconds=120)))
        self.assertFalse(
            bs.is_fresh(NOW, NOW + timedelta(seconds=120, microseconds=1))
        )
        self.assertFalse(bs.is_fresh(NOW, NOW + timedelta(minutes=10)))

    def test_loopback_peer(self) -> None:
        self.assertTrue(bs.is_loopback_peer("127.0.0.1"))
        for peer in ("192.168.0.10", "::1", "127.0.0.2", None, ""):
            self.assertFalse(bs.is_loopback_peer(peer))


class ConfigInputTest(unittest.TestCase):
    def test_valid_input_and_fingerprint(self) -> None:
        result = bs.validate_config_input(
            bs.b64url_encode(RFC_PUBLIC_KEY), 8123
        )
        self.assertEqual(result["ha_port"], 8123)
        digest = hashlib.sha256(RFC_PUBLIC_KEY).hexdigest()
        groups = [digest[i : i + 4] for i in range(0, 64, 4)]
        expected = " ".join(groups[:8]) + "\n" + " ".join(groups[8:])
        self.assertEqual(result["fingerprint"], expected)
        self.assertEqual(bs.format_fingerprint(RFC_PUBLIC_KEY), expected)

    def test_invalid_public_keys(self) -> None:
        for bad in ("", "not base64url!", bs.b64url_encode(b"\x00" * 31),
                    bs.b64url_encode(b"\x00" * 33), None, 42):
            with self.subTest(bad=bad):
                with self.assertRaises(bs.BeliefValidationError) as ctx:
                    bs.validate_config_input(bad, 8123)
                self.assertEqual(ctx.exception.code, "invalid_public_key")

    def test_invalid_ports(self) -> None:
        key = bs.b64url_encode(RFC_PUBLIC_KEY)
        for bad in (0, 80, 1023, 65536, "8123", True, None, 8123.5):
            with self.subTest(bad=bad):
                with self.assertRaises(bs.BeliefValidationError) as ctx:
                    bs.validate_config_input(key, bad)
                self.assertEqual(ctx.exception.code, "invalid_port")
        self.assertEqual(bs.validate_config_input(key, 1024)["ha_port"], 1024)
        self.assertEqual(bs.validate_config_input(key, 65535)["ha_port"], 65535)

    def test_b64url_strictness(self) -> None:
        self.assertEqual(bs.b64url_decode_strict("AA=="), b"\x00")
        self.assertEqual(bs.b64url_decode_strict("AA"), b"\x00")
        for bad in ("AB", "A", "a+b/", "a b", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(bs.BeliefValidationError):
                    bs.b64url_decode_strict(bad)


class EntitySpecTest(unittest.TestCase):
    def test_entity_table_matches_design_section_3(self) -> None:
        expected = {
            "sensor.belief_balcony_room_lower",
            "sensor.belief_balcony_room_upper",
            "sensor.belief_balcony_ghost_lower",
            "sensor.belief_balcony_ghost_upper",
            "binary_sensor.belief_balcony_suspect",
            "sensor.belief_balcony_decision",
            "sensor.belief_window_room_lower",
            "sensor.belief_window_room_upper",
            "sensor.belief_window_ghost_lower",
            "sensor.belief_window_ghost_upper",
            "binary_sensor.belief_window_suspect",
            "sensor.belief_window_decision",
            "sensor.belief_shadow_health",
        }
        specs = bs.entity_specs()
        self.assertEqual({s.suggested_entity_id for s in specs}, expected)
        self.assertEqual(len(specs), 13)
        # unique_ids are stable and distinct.
        self.assertEqual(len({s.unique_id for s in specs}), 13)
        for spec in specs:
            self.assertTrue(spec.unique_id.startswith("belief_shadow_"))
            platform = spec.suggested_entity_id.split(".")[0]
            self.assertEqual(spec.platform, platform)
        self.assertEqual(bs.DECISIONS, ("present", "absent", "suspect", "abstain"))
        self.assertEqual(bs.DEVICE_NAME, "Belief Shadow (phantom)")

    def test_value_and_attribute_mapping(self) -> None:
        store = bs.BeliefStore(expected_public_key=RFC_PUBLIC_KEY)
        accepted = store.accept(make_envelope(make_payload()), NOW)
        by_id = {s.suggested_entity_id: s for s in bs.entity_specs()}

        value, attrs = bs.entity_value_and_attributes(
            by_id["sensor.belief_balcony_room_lower"], accepted
        )
        self.assertEqual(value, 0.10)
        self.assertIs(attrs["shadow"], True)
        self.assertEqual(attrs["interval_kind"], "scenario_envelope")
        self.assertEqual(attrs["model_version"], "phase1a-v1")
        self.assertEqual(attrs["updated_utc"], "2026-12-28T03:00:00Z")
        self.assertEqual(attrs["target_interval"], [0.05, 0.70])
        self.assertEqual(attrs["misattribution_interval"], [0.00, 0.15])
        self.assertEqual(attrs["reason"], "target on, no corroboration")
        self.assertEqual(attrs["fault_probs"]["ghost"], [0.02, 0.40])

        value, _ = bs.entity_value_and_attributes(
            by_id["binary_sensor.belief_window_suspect"], accepted
        )
        self.assertIs(value, False)
        value, _ = bs.entity_value_and_attributes(
            by_id["sensor.belief_window_decision"], accepted
        )
        self.assertEqual(value, "abstain")
        value, attrs = bs.entity_value_and_attributes(
            by_id["sensor.belief_shadow_health"], accepted
        )
        self.assertEqual(value, "subscribed")
        self.assertEqual(attrs["last_event_utc"], "2026-12-28T02:59:30Z")

    def test_no_fresh_belief_means_no_value(self) -> None:
        for spec in bs.entity_specs():
            value, attrs = bs.entity_value_and_attributes(spec, None)
            self.assertIsNone(value)
            self.assertIs(attrs["shadow"], True)


class StaticAuditTest(unittest.TestCase):
    """Shadow-mode guarantee: no action path exists in the code at all."""

    FORBIDDEN = (
        "async_register",          # service registration (register_view is ok)
        "hass.services",
        "call_service",
        "async_call",
        "turn_on",
        "turn_off",
        "async_track_state_change",
        "bus.async_listen",
        "bus.async_fire",
        "ClientSession",           # outbound HTTP
        "urllib",
        "requests.",
        "socket",
        "subprocess",
    )

    def test_no_action_path_in_integration_code(self) -> None:
        for path in sorted(INTEGRATION_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for needle in self.FORBIDDEN:
                with self.subTest(file=path.name, needle=needle):
                    self.assertNotIn(needle, text)

    def test_belief_state_is_ha_independent(self) -> None:
        text = (INTEGRATION_DIR / "belief_state.py").read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                self.assertNotIn("homeassistant", stripped)
                self.assertNotIn("aiohttp", stripped)
                self.assertNotIn("voluptuous", stripped)

    def test_manifest_and_strings(self) -> None:
        manifest = json.loads(
            (INTEGRATION_DIR / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["domain"], "belief_shadow")
        self.assertIs(manifest["config_flow"], True)
        self.assertEqual(manifest["iot_class"], "local_push")
        self.assertTrue(manifest["version"])
        strings = json.loads(
            (INTEGRATION_DIR / "strings.json").read_text(encoding="utf-8")
        )
        self.assertIn("confirm", strings["config"]["step"])


if __name__ == "__main__":
    unittest.main()
