#!/usr/bin/env python3
"""Phase 1a tests, copied to run against the shadow-mode copy of the model.

Copied from phase1a/tests/test_phantom_phase1a.py (2026-12-28); only the
import path changed (belief.phantom_phase1a) so the copied model +
config.json in addon/app/belief/ are verified to behave identically.
Run: python3 -m unittest discover -s shadow/tests -v
"""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "addon" / "app"))

from belief.phantom_phase1a import (  # noqa: E402
    JST,
    Observation,
    Timeline,
    Event,
    load_config,
    normalize_history,
    run_filter,
)

CONFIG = load_config()
T0 = datetime(2026, 12, 19, 20, 0, tzinfo=JST)


def obs(minute, target="off", support=False, transitions=0, uncorroborated=0):
    return Observation(
        t=T0 + timedelta(minutes=minute),
        target_state=target,
        support_activity=support,
        support_known=target not in ("unavailable", "unknown"),
        mechanics_state="off",
        whole_room_state="on" if target == "on" or support else "off",
        target_transitions=transitions,
        continuous_on_minutes=float(uncorroborated),
        uncorroborated_minutes=uncorroborated,
    )


def present_then_unavailable(unavailable_minutes=117):
    seq = [obs(i, target="on", support=True) for i in range(30)]
    seq += [
        obs(30 + i, target="unavailable") for i in range(unavailable_minutes)
    ]
    return seq


class TestIntervals(unittest.TestCase):
    def test_intervals_stay_in_unit_interval(self):
        seq = (
            [obs(i, target="on", support=True) for i in range(20)]
            + [obs(20 + i, target="on", support=False, uncorroborated=i + 1) for i in range(90)]
            + [obs(110 + i, target="off") for i in range(30)]
            + [obs(140 + i, target="unavailable") for i in range(30)]
        )
        for r in run_filter(seq, CONFIG, "balcony"):
            for interval in (
                r.target_interval, r.room_interval,
                r.ghost_interval, r.misattribution_interval,
            ):
                lo, hi = interval
                self.assertGreaterEqual(lo, 0.0)
                self.assertLessEqual(hi, 1.0)
                self.assertLessEqual(lo, hi)
            for lo, hi in r.fault_envelope.values():
                self.assertGreaterEqual(lo, 0.0)
                self.assertLessEqual(hi, 1.0)
                self.assertLessEqual(lo, hi)

    def test_decision_vocabulary(self):
        seq = [obs(i, target="on", support=False, uncorroborated=i) for i in range(60)]
        for r in run_filter(seq, CONFIG, "balcony"):
            self.assertIn(r.decision, {"present", "absent", "suspect", "abstain"})


class TestUnavailable(unittest.TestCase):
    def test_unavailable_never_absent(self):
        results = run_filter(present_then_unavailable(), CONFIG, "balcony")
        unavailable_results = results[30:]
        self.assertEqual(len(unavailable_results), 117)
        for r in unavailable_results:
            self.assertEqual(r.decision, "abstain")

    def test_unavailable_does_not_lower_room_upper_bound(self):
        results = run_filter(present_then_unavailable(), CONFIG, "balcony")
        before = results[29].room_interval[1]
        for r in results[30:]:
            self.assertGreaterEqual(r.room_interval[1], before - 1e-9)

    def test_unknown_is_not_off(self):
        seq = [obs(i, target="on", support=True) for i in range(10)]
        seq += [obs(10 + i, target="unknown") for i in range(10)]
        results = run_filter(seq, CONFIG, "balcony")
        for r in results[10:]:
            self.assertEqual(r.decision, "abstain")
            self.assertNotEqual(r.obs.target_state, "off")


class TestReproducibilityAndCausality(unittest.TestCase):
    def _seq(self):
        return (
            [obs(i, target="off") for i in range(10)]
            + [obs(10 + i, target="on", support=True) for i in range(10)]
            + [obs(20 + i, target="on", support=False, uncorroborated=i + 1) for i in range(40)]
        )

    def test_same_input_same_output(self):
        a = run_filter(self._seq(), CONFIG, "balcony")
        b = run_filter(self._seq(), CONFIG, "balcony")
        self.assertEqual(
            [(r.decision, r.room_interval, r.ghost_interval) for r in a],
            [(r.decision, r.room_interval, r.ghost_interval) for r in b],
        )

    def test_no_future_reference(self):
        """Prefix of a run must equal the run on the prefix alone."""
        seq = self._seq()
        full = run_filter(seq, CONFIG, "balcony")
        prefix = run_filter(seq[:35], CONFIG, "balcony")
        self.assertEqual(
            [(r.decision, r.room_interval) for r in full[:35]],
            [(r.decision, r.room_interval) for r in prefix],
        )


class TestNormalization(unittest.TestCase):
    def test_unknown_state_preserved_not_coerced(self):
        raw = {
            "binary_sensor.bedroom_presence_sensor_fp2_f9cb_presence_sensor_4": [
                {"state": "on", "t": "2026-12-19 11:00:00+00:00", "v": None},
                {"state": "unavailable", "t": "2026-12-19 11:05:00+00:00", "v": None},
                {"state": "weird", "t": "2026-12-19 11:10:00+00:00", "v": None},
            ]
        }
        timelines = {s: Timeline(ev) for s, ev in normalize_history(raw).items()}
        tl = timelines[4]
        self.assertEqual(tl.state_at(datetime(2026, 12, 19, 20, 6, tzinfo=JST)), "unavailable")
        self.assertEqual(tl.state_at(datetime(2026, 12, 19, 20, 11, tzinfo=JST)), "weird")
        self.assertEqual(tl.state_at(datetime(2026, 12, 19, 19, 59, tzinfo=JST)), "unknown")

    def test_config_thresholds_present(self):
        th = CONFIG["thresholds"]
        for key in (
            "present_target_lower", "present_room_lower", "absent_room_upper",
            "suspect_ghost_lower", "suspect_uncorroborated_minutes",
        ):
            self.assertIn(key, th)
        self.assertIn("model_version", CONFIG)


class TestGhostBehaviour(unittest.TestCase):
    def test_long_uncorroborated_on_eventually_suspect(self):
        seq = [obs(i, target="off") for i in range(10)]
        seq += [obs(10 + i, target="on", support=True) for i in range(5)]
        seq += [
            obs(15 + i, target="on", support=False, uncorroborated=i + 1)
            for i in range(90)
        ]
        results = run_filter(seq, CONFIG, "balcony")
        decisions = [r.decision for r in results]
        self.assertIn("suspect", decisions)
        # Not suspect immediately at onset.
        self.assertNotEqual(decisions[10], "suspect")

    def test_supported_on_not_immediately_suspect(self):
        seq = [obs(i, target="off") for i in range(10)]
        seq += [obs(10 + i, target="on", support=True) for i in range(30)]
        results = run_filter(seq, CONFIG, "balcony")
        self.assertNotIn("suspect", [r.decision for r in results])


if __name__ == "__main__":
    unittest.main()
