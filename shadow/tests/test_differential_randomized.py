#!/usr/bin/env python3
"""Randomized differential tests: shadow engine vs phase1a (2026-12-29).

Extends the single-case observation-equivalence test in
test_engine_db.py to seeded random event traces, and checks restart
warm-replay vs continuous running, plus engine determinism.
Standard library only.
"""

import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "addon" / "app"))

from belief.db import BeliefDB  # noqa: E402
from belief.engine import BeliefEngine, entity_id_for_sensor  # noqa: E402
from belief.phantom_phase1a import (  # noqa: E402
    Event, Timeline, build_observations, load_config,
)

T0 = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
CONFIG = load_config()
STATES = ["on", "off", "off", "on", "unavailable", "unknown"]


def at(minutes, seconds=0):
    return T0 + timedelta(minutes=minutes, seconds=seconds)


def random_events(rng, minutes):
    """{sensor: [(minute, second, state)]} with sub-minute events,
    duplicate timestamps (last wins) and unavailable runs."""
    events = {}
    for sensor in range(1, 12):
        pts = [(0, 0, rng.choice(["on", "off"]))]
        t = 0
        while t < minutes:
            t += rng.choice([1, 2, 3, 5, 9, 17])
            if t >= minutes:
                break
            pts.append((t, rng.choice([0, 0, 15, 30, 59]),
                        rng.choice(STATES)))
            if rng.random() < 0.1:  # duplicate timestamp
                pts.append((pts[-1][0], pts[-1][1], rng.choice(STATES)))
        events[sensor] = pts
    return events


class DifferentialCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = BeliefDB(Path(self.tmp.name) / "belief.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def ingest_events(self, engine, events):
        for sensor, pts in events.items():
            for minute, second, state in pts:
                engine.ingest_observation(
                    entity_id=entity_id_for_sensor(sensor), state=state,
                    received_utc=at(minute, second),
                    last_changed=at(minute, second))


class TestObservationEquivalenceRandomized(DifferentialCase):
    def test_engine_equals_build_observations(self):
        rng = random.Random(20261229)
        for trial in range(12):
            minutes = 90
            events = random_events(rng, minutes)
            self.ingest_events(BeliefEngine(self.db, CONFIG), events)
            timelines = {}
            for sensor, pts in events.items():
                # phase1a normalize_history keeps last row per timestamp;
                # engine _fold_event does the same. Mirror that here.
                by_t = {}
                for minute, second, state in pts:
                    by_t[at(minute, second)] = state
                timelines[sensor] = Timeline(
                    [Event(t=t, state=s) for t, s in sorted(by_t.items())])
            for zone, target in (("balcony", 4), ("window", 9)):
                expected = build_observations(
                    timelines, target, CONFIG["support_sensors"],
                    CONFIG["mechanics_sensor"], CONFIG["whole_room_sensor"],
                    at(1), at(minutes))
                engine = BeliefEngine(self.db, CONFIG)
                engine.load_readback(self.db.rows("observations"))
                for i, exp in enumerate(expected, start=1):
                    engine.tick(at(i), record=False)
                    self.assertEqual(engine.last_observations[zone], exp,
                                     f"trial {trial} {zone} minute {i}")
            # Reset DB rows for next trial by fresh DB file.
            self.db.close()
            self.db = BeliefDB(Path(self.tmp.name) / f"belief{trial}.db")


class TestReplayDeterminism(DifferentialCase):
    def _run(self, events, minutes, restart_at=None):
        engine = BeliefEngine(self.db, CONFIG)
        self.ingest_events(engine, events)
        payloads = []
        for i in range(1, minutes + 1):
            if restart_at is not None and i == restart_at:
                # Restart: new engine, read back stored observations,
                # warm-replay up to previous tick, then continue live.
                engine = BeliefEngine(self.db, CONFIG)
                engine.load_readback(self.db.rows("observations"))
                engine.replay(at(1), at(i - 1))
            payloads.append(engine.tick(at(i), record=False)
                            or engine.last_observations)
        state = {
            zone: {name: dict(f.belief) for name, f in z.filters.items()}
            for zone, z in engine.zones.items()
        }
        obs = dict(engine.last_observations)
        return state, obs

    def test_restart_warm_replay_equals_continuous(self):
        rng = random.Random(777)
        for trial in range(6):
            minutes = 120
            events = random_events(rng, minutes)
            state_a, obs_a = self._run(events, minutes)
            self.db.close()
            self.db = BeliefDB(Path(self.tmp.name) / f"replay{trial}.db")
            state_b, obs_b = self._run(events, minutes, restart_at=61)
            self.assertEqual(obs_a, obs_b, f"trial {trial}")
            for zone in state_a:
                for name in state_a[zone]:
                    self.assertEqual(state_a[zone][name],
                                     state_b[zone][name],
                                     f"trial {trial} {zone} {name}")
            self.db.close()
            self.db = BeliefDB(Path(self.tmp.name) / f"replay{trial}b.db")

    def test_same_events_same_state(self):
        rng = random.Random(99)
        events = random_events(rng, 90)
        state_a, _ = self._run(events, 90)
        self.db.close()
        self.db = BeliefDB(Path(self.tmp.name) / "again.db")
        state_b, _ = self._run(events, 90)
        self.assertEqual(state_a, state_b)


if __name__ == "__main__":
    unittest.main()
