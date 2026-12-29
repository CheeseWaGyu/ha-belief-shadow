#!/usr/bin/env python3
"""Tests for the Phase 3 shadow-mode engine + extension DB + process entry.

Standard library only. Run from shadow/:
    python3 -m unittest discover -s tests -v
"""

import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "addon" / "app"))

from belief.db import TABLES, BeliefDB, fmt_utc, parse_utc  # noqa: E402
from belief.engine import (  # noqa: E402
    BeliefEngine,
    canonical_payload_json,
    entity_id_for_sensor,
)
from belief.main import BeliefService, run  # noqa: E402
from belief.phantom_phase1a import (  # noqa: E402
    Event,
    Timeline,
    build_observations,
    load_config,
)

T0 = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
CONFIG = load_config()


def at(minutes):
    return T0 + timedelta(minutes=minutes)


class EngineDbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "belief.db"
        self.db = BeliefDB(self.db_path)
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


class TestDB(EngineDbTestCase):
    def test_schema_wal_and_nullable_columns(self):
        self.assertEqual(self.db.journal_mode(), "wal")
        self.assertEqual(self.db.integrity_check(), "ok")
        tables = {
            r[0]
            for r in self.db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        for table in TABLES:
            self.assertIn(table, tables)
        # last_updated / last_reported / context_id may be NULL.
        self.ingest(4, "on", 0)
        row = self.db.rows("observations")[0]
        self.assertIsNone(row["last_updated_utc"])
        self.assertIsNone(row["last_reported_utc"])
        self.assertIsNone(row["context_id"])

    def test_append_only_triggers_on_all_tables(self):
        self.ingest(4, "on", 0)
        self.db.insert_gap(at(0), at(1), "disconnect")
        self.db.register_model_version("phase1a-v2", CONFIG)
        belief_id = self.db.insert_belief(
            at(1), "balcony", (0.1, 0.9), (0.1, 0.9), (0.0, 0.5),
            (0.0, 0.5), {"ghost": (0.0, 0.5)}, "abstain", "test",
            "phase1a-v2", input_watermark=1,
        )
        self.db.insert_decision(at(1), "notify", "no_notify", {}, belief_id)
        self.db.insert_intervention(at(1), "none", "noop", "balcony", belief_id)
        label_id = self.db.insert_label(
            at(0), at(1), "balcony", "unknown", "weak_corroboration"
        )
        self.db.insert_episode("suspect", "balcony", at(0), at(1), 0.6, label_id)
        self.db.insert_health(at(1), "connected", "phase1a-v2", "0.1.0")
        for table in TABLES:
            self.assertGreater(self.db.table_count(table), 0, table)
            with self.assertRaises(sqlite3.IntegrityError, msg=table):
                self.db.conn.execute(f"UPDATE {table} SET rowid = rowid")
            self.db.conn.rollback()
            with self.assertRaises(sqlite3.IntegrityError, msg=table):
                self.db.conn.execute(f"DELETE FROM {table}")
            self.db.conn.rollback()

    def test_hash_chain_verifies_and_detects_tamper(self):
        for i, state in enumerate(["on", "off", "on", "unavailable"]):
            self.ingest(4, state, i)
        ok, checked, bad = self.db.verify_hash_chain()
        self.assertTrue(ok)
        self.assertEqual(checked, 4)
        self.assertIsNone(bad)
        # Simulate an out-of-band edit (trigger dropped by an attacker /
        # retention job): the chain must notice.
        self.db.conn.execute("DROP TRIGGER trg_observations_no_update")
        self.db.conn.execute(
            "UPDATE observations SET state = 'off' WHERE id = 1"
        )
        self.db.conn.commit()
        ok, _, bad = self.db.verify_hash_chain()
        self.assertFalse(ok)
        self.assertEqual(bad, 1)

    def test_model_version_reregister_and_conflict(self):
        self.assertTrue(self.db.register_model_version("phase1a-v2", CONFIG))
        self.assertFalse(self.db.register_model_version("phase1a-v2", CONFIG))
        changed = dict(CONFIG, thresholds=dict(CONFIG["thresholds"]))
        changed["thresholds"]["absent_room_upper"] = 0.3
        with self.assertRaises(ValueError):
            self.db.register_model_version("phase1a-v2", changed)

    def test_recent_observations_readback_window(self):
        self.ingest(4, "on", 0)
        self.engine.ingest_observation(
            entity_id=entity_id_for_sensor(4), state="off",
            received_utc=at(60 * 24 * 10), source="subscribe",
            last_changed=at(60 * 24 * 10),
        )
        rows = self.db.recent_observations(days=7, now=at(60 * 24 * 10))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "off")


class TestObservationEquivalence(EngineDbTestCase):
    def test_engine_observation_equals_build_observations(self):
        # A mixed event history across target/support/mechanics/whole-room.
        events = {
            1: [(0, "on"), (25, "off"), (40, "on")],
            2: [(0, "off"), (5, "on"), (12, "off"), (41, "on"), (45, "off")],
            3: [(0, "off")],
            4: [(0, "off"), (3, "on"), (20, "off"), (22, "on"),
                (23, "off"), (24, "on"), (50, "unavailable"), (55, "on")],
            5: [(0, "off"), (30, "on"), (33, "off")],
            6: [(0, "off")],
            7: [(0, "off"), (44, "on")],
            8: [(0, "off"), (10, "on"), (11, "off")],
            9: [(0, "off"), (15, "on"), (48, "off")],
            10: [(0, "off")],
            11: [(0, "off"), (6, "on"), (9, "off")],
        }
        for sensor, points in events.items():
            for minute, state in points:
                self.ingest(sensor, state, minute)
        timelines = {
            s: Timeline([Event(t=at(m), state=st) for m, st in pts])
            for s, pts in events.items()
        }
        for zone, target in (("balcony", 4), ("window", 9)):
            expected = build_observations(
                timelines, target, CONFIG["support_sensors"],
                CONFIG["mechanics_sensor"], CONFIG["whole_room_sensor"],
                at(1), at(60),
            )
            # Fresh engine per zone so the uncorroborated counter starts at
            # the same point as build_observations.
            engine = BeliefEngine(self.db, CONFIG)
            engine.load_readback(self.db.rows("observations"))
            for i, exp in enumerate(expected, start=1):
                engine.tick(at(i), record=False)
                got = engine.last_observations[zone]
                self.assertEqual(got, exp, f"{zone} minute {i}")


class TestEngineTick(EngineDbTestCase):
    def test_tick_writes_rows_and_payload_contract(self):
        self.ingest_all_off(0)
        self.ingest(4, "on", 0)
        self.ingest(2, "on", 0)
        payload = self.engine.tick(at(1))
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["seq"], 1)
        self.assertEqual(payload["model_version"], "phase1a-v2")
        self.assertEqual(payload["tick_utc"], fmt_utc(at(1)))
        self.assertEqual(payload["health"]["subscription_state"], "connected")
        self.assertEqual(payload["health"]["last_event_utc"], fmt_utc(at(0)))
        self.assertEqual(set(payload["zones"]), {"balcony", "window"})
        for zone in payload["zones"].values():
            for key in ("room", "target", "ghost", "misattribution"):
                lo, hi = zone[key]
                self.assertLessEqual(0.0, lo)
                self.assertLessEqual(lo, hi)
                self.assertLessEqual(hi, 1.0)
            self.assertIn(
                zone["decision"], {"present", "absent", "suspect", "abstain"}
            )
            self.assertEqual(zone["suspect"], zone["decision"] == "suspect")
            self.assertTrue(zone["reason"])
            self.assertEqual(
                set(zone["fault_probs"]),
                {"normal", "ghost", "stuck_off", "flicker", "unavailable"},
            )
        self.assertEqual(self.db.table_count("beliefs"), 2)
        self.assertEqual(self.db.table_count("decisions"), 8)
        self.assertEqual(self.db.table_count("health"), 1)
        use_cases = {r["use_case"] for r in self.db.rows("decisions")}
        self.assertEqual(
            use_cases, {"notify", "light_hold", "vacuum_gate", "ai_context"}
        )
        payload2 = self.engine.tick(at(2))
        self.assertEqual(payload2["seq"], 2)

    def test_unavailable_never_absent_and_episode_recorded(self):
        self.ingest_all_off(0)
        self.ingest(4, "on", 0)
        self.ingest(2, "on", 0)
        for i in range(1, 11):
            self.engine.tick(at(i))
        self.ingest(4, "unavailable", 10)
        for i in range(11, 71):  # 60 min unavailable
            payload = self.engine.tick(at(i))
            self.assertEqual(payload["zones"]["balcony"]["decision"], "abstain")
        decisions = [
            r for r in self.db.rows("decisions")
            if r["use_case"] == "vacuum_gate"
        ]
        self.assertTrue(
            all(r["recommendation"] == "do_not_start" for r in decisions[-2:])
        )
        # Recovery completes the unavailable episode (not abstain_long).
        self.ingest(4, "on", 70)
        self.engine.tick(at(71))
        episodes = self.db.rows("episodes")
        unavailable = [e for e in episodes if e["kind"] == "unavailable"
                       and e["target"] == "balcony"]
        self.assertEqual(len(unavailable), 1)
        self.assertEqual(parse_utc(unavailable[0]["start_utc"]), at(11))
        self.assertEqual(parse_utc(unavailable[0]["end_utc"]), at(70))

    def test_disconnected_tick_is_abstain_not_absent(self):
        self.ingest_all_off(0)
        for i in range(1, 121):  # long all-off: absent while connected
            payload = self.engine.tick(at(i), liveness_age_sec=0.0)
        self.assertEqual(payload["zones"]["balcony"]["decision"], "absent")
        payload = self.engine.tick(at(121), subscription_state="disconnected")
        self.assertEqual(payload["zones"]["balcony"]["decision"], "abstain")
        self.assertIn("disconnected", payload["zones"]["balcony"]["reason"])
        self.assertEqual(
            payload["health"]["subscription_state"], "disconnected"
        )

    def test_suspect_notifies_and_episode_completes(self):
        self.ingest_all_off(0)
        self.ingest(1, "on", 0)
        self.ingest(4, "on", 0)
        self.ingest(2, "on", 0)
        for i in range(1, 6):
            self.engine.tick(at(i), liveness_age_sec=0.0)
        self.ingest(2, "off", 5)  # support stops; target stays on (ghost-like)
        decisions = []
        for i in range(6, 106):
            payload = self.engine.tick(at(i), liveness_age_sec=0.0)
            decisions.append(payload["zones"]["balcony"]["decision"])
        self.assertIn("suspect", decisions)
        notify = [r["recommendation"] for r in self.db.rows("decisions")
                  if r["use_case"] == "notify"]
        self.assertIn("notify", notify)
        # abstain alone never notifies: every notify row is a suspect tick.
        beliefs = {r["id"]: r for r in self.db.rows("beliefs")}
        for row in self.db.rows("decisions"):
            if row["use_case"] == "notify" and row["recommendation"] == "notify":
                self.assertEqual(beliefs[row["belief_id"]]["decision"], "suspect")
        # Target off completes the suspect episode.
        self.ingest(4, "off", 105)
        self.ingest(1, "off", 105)
        for i in range(106, 116):
            self.engine.tick(at(i), liveness_age_sec=0.0)
        suspect_eps = [e for e in self.db.rows("episodes")
                       if e["kind"] == "suspect" and e["target"] == "balcony"]
        self.assertEqual(len(suspect_eps), 1)
        self.assertGreater(suspect_eps[0]["peak_ghost_L"], 0.0)

    def test_light_hold_cap_and_vacuum_gate_rules(self):
        zone = self.engine.zones["balcony"]
        zone.first_tick_utc = at(0)
        zone.last_support_activity_utc = at(10)
        from belief.phantom_phase1a import Observation

        obs = Observation(
            t=at(30), target_state="off", support_activity=False,
            support_known=True, mechanics_state="off",
            whole_room_state="off", target_transitions=0,
            continuous_on_minutes=0.0, uncorroborated_minutes=0,
        )
        recs = dict(
            (u, r) for u, r, _ in self.engine._recommendations(
                zone, obs, "abstain", "x", (0.1, 0.5), (0.0, 0.4), (0.0, 0.2), at(30)
            )
        )
        self.assertEqual(recs["light_hold"], "hold")       # 20 min <= cap
        self.assertEqual(recs["vacuum_gate"], "do_not_start")
        self.assertEqual(recs["notify"], "no_notify")      # abstain alone
        recs = dict(
            (u, r) for u, r, _ in self.engine._recommendations(
                zone, obs, "abstain", "x", (0.1, 0.5), (0.0, 0.4), (0.0, 0.2), at(41)
            )
        )
        self.assertEqual(recs["light_hold"], "release_hold")  # 31 min > cap
        recs = dict(
            (u, r) for u, r, _ in self.engine._recommendations(
                zone, obs, "absent", "x", (0.0, 0.1), (0.0, 0.1), (0.0, 0.2), at(41)
            )
        )
        self.assertEqual(recs["light_hold"], "allow_off")
        self.assertEqual(recs["vacuum_gate"], "allow_start")

    def test_history_backfill_idempotent_and_gap_api(self):
        points = [{"t": fmt_utc(at(0)), "state": "on"},
                  {"t": fmt_utc(at(30)), "state": "off"}]
        appended = self.engine.ingest_history(
            entity_id_for_sensor(4), points, received_utc=at(60)
        )
        self.assertEqual(appended, 2)
        appended = self.engine.ingest_history(
            entity_id_for_sensor(4), points, received_utc=at(61)
        )
        self.assertEqual(appended, 0)
        self.assertEqual(self.db.table_count("observations"), 2)
        self.assertEqual(self.engine.timeline(4).state_at(at(10)), "on")
        gap_id = self.engine.record_gap(at(0), at(60), "disconnect")
        self.assertEqual(gap_id, 1)
        self.assertEqual(self.db.rows("gaps")[0]["recovered"], 0)


class TestCanonicalPayloadJson(unittest.TestCase):
    def test_exact_string_is_the_signed_artifact(self):
        payload = {"b": 1.0, "a": [1e-07, "x"]}
        text = canonical_payload_json(payload)
        # Sorted keys, compact separators, Python float formatting kept
        # verbatim (1.0, not 1) -- re-serializing in Node could differ.
        self.assertEqual(text, '{"a":[1e-07,"x"],"b":1.0}')
        self.assertEqual(json.loads(text), payload)


class TestRestartReadback(EngineDbTestCase):
    def test_restart_reproduces_state_and_seq(self):
        self.ingest_all_off(0)
        self.ingest(4, "on", 0)
        self.ingest(2, "on", 0)
        self.ingest(2, "off", 20)
        for i in range(1, 42):
            self.engine.tick(at(i))
        # Snapshot the DB as of the last recorded tick at(41); the
        # counterfactual "continuing" tick at(42) must not be in the
        # restarted run's DB.
        self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        snapshot = Path(self.tmp.name) / "snapshot.db"
        shutil.copy(self.db_path, snapshot)
        continuing = self.engine.tick(at(42))
        self.db.close()

        db2 = BeliefDB(snapshot)
        try:
            engine2 = BeliefEngine(db2, CONFIG)
            service2 = BeliefService(db2, engine2)
            info = service2.warm_up(now=at(42))
            self.assertGreater(info["readback_rows"], 0)
            self.assertEqual(info["replayed_ticks"], 41)
            beliefs_before = db2.table_count("beliefs")
            restarted = engine2.tick(at(42))
            # Warm-up appended no beliefs; only the live tick did.
            self.assertEqual(db2.table_count("beliefs"), beliefs_before + 2)
            self.assertEqual(restarted["seq"], continuing["seq"])
            for zone in ("balcony", "window"):
                a, b = continuing["zones"][zone], restarted["zones"][zone]
                self.assertEqual(a["decision"], b["decision"], zone)
                for key in ("room", "target", "ghost", "misattribution"):
                    self.assertAlmostEqual(a[key][0], b[key][0], places=12)
                    self.assertAlmostEqual(a[key][1], b[key][1], places=12)
        finally:
            db2.close()
        # tearDown closes self.db again; reopen a handle to keep it simple.
        self.db = BeliefDB(self.db_path)


class TestServiceAndProcess(EngineDbTestCase):
    def test_status_transitions_emit_backfill_and_gap(self):
        service = BeliefService(self.db, self.engine)
        out = service.handle_message(
            {"type": "observation",
             "entity_id": entity_id_for_sensor(4), "state": "on",
             "last_changed": fmt_utc(at(0)), "received_utc": fmt_utc(at(0)),
             "source": "snapshot", "attributes": {}},
            now=at(0),
        )
        self.assertEqual(out, [])
        out = service.handle_message(
            {"type": "status", "subscription_state": "connected",
             "detail": "", "consumer_public_key": "pk"},
            now=at(1),
        )
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["type"], "backfill_request")
        self.assertEqual(parse_utc(out[0]["start_utc"]), at(0))
        # Repeated connected: no new request.
        out = service.handle_message(
            {"type": "status", "subscription_state": "connected",
             "detail": "", "consumer_public_key": "pk"},
            now=at(2),
        )
        self.assertEqual(out, [])
        service.handle_message(
            {"type": "status", "subscription_state": "disconnected",
             "detail": "lost", "consumer_public_key": None},
            now=at(10),
        )
        out = service.handle_message(
            {"type": "status", "subscription_state": "connected",
             "detail": "", "consumer_public_key": "pk"},
            now=at(25),
        )
        self.assertEqual(out[0]["type"], "backfill_request")
        gaps = self.db.rows("gaps")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["reason"], "disconnect")
        self.assertEqual(parse_utc(gaps[0]["start_utc"]), at(10))
        self.assertEqual(parse_utc(gaps[0]["end_utc"]), at(25))
        msg = service.tick(at(26))
        self.assertEqual(msg["type"], "belief_update")
        # Contract: payload travels as the exact canonical JSON string
        # Python generated (the downstream signature target), not as an
        # object to be re-serialized.
        self.assertNotIn("payload", msg)
        self.assertIsInstance(msg["payload_json"], str)
        payload = json.loads(msg["payload_json"])
        self.assertEqual(payload["health"]["subscription_state"], "connected")
        self.assertEqual(msg["payload_json"], canonical_payload_json(payload))

    def test_run_with_mock_shim_jsonl(self):
        shim = Path(self.tmp.name) / "shim.py"
        received = Path(self.tmp.name) / "received.jsonl"
        shim.write_text(
            "import json, sys\n"
            "print(json.dumps({'type':'status',"
            "'subscription_state':'connected','detail':'',"
            "'consumer_public_key':None}), flush=True)\n"
            "for line in sys.stdin:\n"
            f"    open({str(received)!r},'a').write(line)\n"
            "    if json.loads(line).get('type') == 'shutdown':\n"
            "        break\n",
            encoding="utf-8",
        )
        data_dir = Path(self.tmp.name) / "data"
        code = run(
            data_dir,
            f"{sys.executable} {shim}",
            tick_seconds=0.2,
            max_ticks=2,
        )
        self.assertEqual(code, 0)
        messages = [
            json.loads(line)
            for line in received.read_text(encoding="utf-8").splitlines()
        ]
        updates = [m for m in messages if m["type"] == "belief_update"]
        self.assertEqual(len(updates), 2)
        self.assertTrue(all("payload" not in u for u in updates))
        seqs = [json.loads(u["payload_json"])["seq"] for u in updates]
        self.assertEqual(seqs, [1, 2])
        self.assertEqual(messages[-1]["type"], "shutdown")
        db = BeliefDB(data_dir / "belief.db")
        try:
            self.assertEqual(db.table_count("health"), 2)
            self.assertEqual(db.table_count("beliefs"), 4)
            self.assertEqual(db.table_count("model_versions"), 1)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
