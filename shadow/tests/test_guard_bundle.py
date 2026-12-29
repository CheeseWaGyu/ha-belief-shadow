#!/usr/bin/env python3
"""Addon 0.3.0 bundle tests: freshness guard, asymmetric absent guard,
shim heartbeat liveness, epsilon outward widening.

Design: files/freshness-asymmetric-guard-2026-12-29.md and
files/differential-rounding-2026-12-29.md. Standard library only.
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "addon" / "app"))

import belief.engine as engine_mod  # noqa: E402
from belief.db import BeliefDB  # noqa: E402
from belief.engine import (  # noqa: E402
    ENVELOPE_EPSILON,
    BeliefEngine,
    entity_id_for_sensor,
    widen_outward,
)
from belief.guard import GuardInputs, apply_guards, is_stale  # noqa: E402
from belief.main import BeliefService  # noqa: E402
from belief.phantom_phase1a import _envelope, load_config  # noqa: E402

T0 = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
CONFIG = load_config()
SHIM = (
    Path(__file__).resolve().parents[1]
    / "addon" / "app" / "consumer" / "shim.mjs"
)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


class GuardBundleTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = BeliefDB(Path(self.tmp.name) / "belief.db")
        self.engine = BeliefEngine(self.db, CONFIG)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def ingest(self, sensor, state, minute, source="subscribe"):
        return self.engine.ingest_observation(
            entity_id=entity_id_for_sensor(sensor),
            state=state,
            received_utc=at(minute),
            source=source,
            last_changed=at(minute),
        )

    def ingest_all_off(self, minute=0):
        for s in range(1, 12):
            self.ingest(s, "off", minute, source="snapshot")

    def reach_absent(self):
        """Long all-off with fresh liveness: absent equilibrium."""
        self.ingest_all_off(0)
        payload = None
        for i in range(1, 121):
            payload = self.engine.tick(at(i), liveness_age_sec=0.0)
        self.assertEqual(payload["zones"]["balcony"]["decision"], "absent")
        return payload


class TestGuardUnits(unittest.TestCase):
    def test_stale_boundaries(self):
        base = dict(support_activity=False, support_known=True,
                    subscription_state="connected")
        self.assertFalse(is_stale(GuardInputs(liveness_age_sec=180.0, **base)))
        self.assertTrue(is_stale(GuardInputs(liveness_age_sec=180.1, **base)))
        self.assertTrue(is_stale(GuardInputs(liveness_age_sec=None, **base)))
        self.assertTrue(is_stale(GuardInputs(
            support_activity=False, support_known=True,
            subscription_state="disconnected", liveness_age_sec=0.0)))

    def test_downgrade_only(self):
        fresh_support = GuardInputs(
            support_activity=True, support_known=True,
            subscription_state="connected", liveness_age_sec=0.0)
        self.assertEqual(apply_guards("absent", "r", fresh_support)[0], "abstain")
        self.assertEqual(apply_guards("present", "r", fresh_support),
                         ("present", "r"))  # never created, never removed
        self.assertEqual(apply_guards("abstain", "r", fresh_support),
                         ("abstain", "r"))
        stale = GuardInputs(
            support_activity=False, support_known=True,
            subscription_state="connected", liveness_age_sec=999.0)
        for decisive in ("absent", "present", "suspect"):
            self.assertEqual(apply_guards(decisive, "r", stale)[0], "abstain")


class TestEngineGuards(GuardBundleTestCase):
    def test_fresh_normal_path_unchanged(self):
        payload = self.reach_absent()
        self.assertEqual(payload["health"]["guard_fired"], [])
        self.assertEqual(payload["health"]["liveness_age_sec"], 0.0)
        self.assertEqual(payload["addon_version"], "0.3.0")

    def test_stale_downgrades_absent_to_abstain(self):
        self.reach_absent()
        payload = self.engine.tick(at(121), liveness_age_sec=181.0)
        zone = payload["zones"]["balcony"]
        self.assertEqual(zone["decision"], "abstain")
        self.assertIn("freshness guard", zone["reason"])
        self.assertIn("balcony:freshness", payload["health"]["guard_fired"])
        self.assertEqual(payload["health"]["liveness_age_sec"], 181.0)
        # Recorded decision is the guarded one: vacuum must not start.
        vacuum = [r for r in self.db.rows("decisions")
                  if r["use_case"] == "vacuum_gate"]
        self.assertEqual(vacuum[-1]["recommendation"], "do_not_start")

    def test_never_confirmed_liveness_is_stale(self):
        self.reach_absent()
        payload = self.engine.tick(at(121))  # liveness_age_sec=None
        self.assertEqual(payload["zones"]["balcony"]["decision"], "abstain")
        self.assertIn("never confirmed",
                      payload["zones"]["balcony"]["reason"])
        self.assertIsNone(payload["health"]["liveness_age_sec"])

    def test_asymmetric_guard_cancels_absent_when_support_on(self):
        self.reach_absent()
        # Corroborating zone turns on; force the unguarded decision to
        # absent to isolate the guard wiring from the model transition.
        self.ingest(5, "on", 120)  # Desk Chair support zone
        with mock.patch.object(
            engine_mod, "decide", return_value=("absent", "forced absent")
        ):
            payload = self.engine.tick(at(121), liveness_age_sec=0.0)
        zone = payload["zones"]["balcony"]
        self.assertEqual(zone["decision"], "abstain")
        self.assertIn("asymmetric guard", zone["reason"])
        self.assertIn("balcony:asymmetric", payload["health"]["guard_fired"])
        beliefs = self.db.rows("beliefs")
        self.assertEqual(beliefs[-2]["decision"], "abstain")  # balcony row


class TestHeartbeatLiveness(GuardBundleTestCase):
    def _service_absent(self):
        service = BeliefService(self.db, self.engine)
        service.handle_message(
            {"type": "status", "subscription_state": "connected",
             "detail": "", "consumer_public_key": "pk"},
            now=at(0),
        )
        self.ingest_all_off(0)
        for i in range(1, 121):
            service.handle_message(
                {"type": "status", "subscription_state": "connected",
                 "detail": "", "consumer_public_key": "pk",
                 "heartbeat": True, "heartbeat_seq": i},
                now=at(i),
            )
            msg = service.tick(at(i))
        payload = json.loads(msg["payload_json"])
        self.assertEqual(payload["zones"]["balcony"]["decision"], "absent")
        return service

    def test_heartbeat_keeps_quiet_room_fresh(self):
        service = self._service_absent()
        # No events for 2 more minutes, heartbeat only: still absent.
        for i in (121, 122):
            service.handle_message(
                {"type": "status", "subscription_state": "connected",
                 "detail": "", "consumer_public_key": "pk",
                 "heartbeat": True, "heartbeat_seq": i},
                now=at(i),
            )
            payload = json.loads(service.tick(at(i))["payload_json"])
        self.assertEqual(payload["zones"]["balcony"]["decision"], "absent")
        self.assertEqual(payload["health"]["guard_fired"], [])

    def test_missing_heartbeat_goes_stale(self):
        service = self._service_absent()
        # Path dies silently: no messages after minute 120. At +4 min the
        # liveness age exceeds 180 s and absent must stop.
        payload = json.loads(service.tick(at(124))["payload_json"])
        self.assertEqual(payload["zones"]["balcony"]["decision"], "abstain")
        self.assertIn("freshness guard",
                      payload["zones"]["balcony"]["reason"])

    def test_heartbeat_does_not_retrigger_backfill(self):
        service = BeliefService(self.db, self.engine)
        out = service.handle_message(
            {"type": "status", "subscription_state": "connected",
             "detail": "", "consumer_public_key": "pk"},
            now=at(0),
        )
        self.assertEqual(out, [])  # first connect, no prior event
        for i in range(1, 5):
            out = service.handle_message(
                {"type": "status", "subscription_state": "connected",
                 "detail": "", "consumer_public_key": "pk",
                 "heartbeat": True, "heartbeat_seq": i},
                now=at(i),
            )
            self.assertEqual(out, [])


class TestEpsilonWidening(GuardBundleTestCase):
    def test_widen_outward_unit(self):
        self.assertEqual(ENVELOPE_EPSILON, 1e-9)
        lo, hi = widen_outward((0.25, 0.75))
        self.assertAlmostEqual(lo, 0.25 - 1e-9, places=15)
        self.assertAlmostEqual(hi, 0.75 + 1e-9, places=15)
        self.assertEqual(widen_outward((0.0, 1.0)), (0.0, 1.0))
        lo, hi = widen_outward((5e-10, 1.0 - 5e-10))
        self.assertEqual((lo, hi), (0.0, 1.0))

    def test_published_intervals_are_widened(self):
        payload = self.reach_absent()
        zone = self.engine.zones["balcony"]
        raw_room = _envelope([f.p_room() for f in zone.filters.values()])
        pub = payload["zones"]["balcony"]["room"]
        self.assertAlmostEqual(pub[0], max(0.0, raw_room[0] - 1e-9),
                               places=15)
        self.assertAlmostEqual(pub[1], min(1.0, raw_room[1] + 1e-9),
                               places=15)
        for key in ("room", "target", "ghost", "misattribution"):
            lo, hi = payload["zones"]["balcony"][key]
            self.assertTrue(0.0 <= lo <= hi <= 1.0)
        for lo, hi in payload["zones"]["balcony"]["fault_probs"].values():
            self.assertTrue(0.0 <= lo <= hi <= 1.0)


class TestShimHeartbeatStatic(unittest.TestCase):
    def test_heartbeat_and_manifest_unchanged(self):
        src = SHIM.read_text(encoding="utf-8")
        self.assertIn("BELIEF_HEARTBEAT_MS", src)
        self.assertIn('"60000"', src)
        self.assertIn("heartbeat_seq", src)
        self.assertIn("setInterval", src)
        # Grant manifest must not change: same version, zero actions.
        self.assertIn('version: "0.2.0"', src)
        self.assertRegex(src, r"actions:\s*\[\]")
        self.assertRegex(src, r"camera_snapshots:\s*\[\]")


if __name__ == "__main__":
    unittest.main()
