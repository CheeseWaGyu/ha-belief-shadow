#!/usr/bin/env python3
"""Randomized hash-chain tamper tests (2026-12-29).

Existing coverage (test_engine_db.py): append-only triggers on all
tables, chain verifies, one out-of-band state edit detected. This
extends to random row counts and tampering each hashed field.
Known gap (documented in report): chain covers observations only;
tail truncation is undetectable without an external anchor.
"""

import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "addon" / "app"))

from belief.db import BeliefDB  # noqa: E402
from belief.engine import entity_id_for_sensor  # noqa: E402

T0 = datetime(2026, 12, 28, tzinfo=timezone.utc)
HASHED_FIELDS = ("entity_id", "state", "source", "context_id",
                 "received_utc", "last_changed_utc")


class TestHashChainRandomized(unittest.TestCase):
    def _db_with_rows(self, rng, rows):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = BeliefDB(Path(tmp.name) / "belief.db")
        self.addCleanup(db.close)
        for i in range(rows):
            t = T0 + timedelta(minutes=i)
            db.insert_observation(
                entity_id=entity_id_for_sensor(rng.randrange(1, 12)),
                state=rng.choice(["on", "off", "unavailable"]),
                received_utc=t, source="subscribe", last_changed_utc=t,
                context_id=f"ctx{i}")
        return db

    def test_random_chains_verify(self):
        rng = random.Random(20261229)
        for rows in (1, 2, 17, 200):
            db = self._db_with_rows(rng, rows)
            ok, checked, bad = db.verify_hash_chain()
            self.assertTrue(ok)
            self.assertEqual(checked, rows)
            self.assertIsNone(bad)

    def test_tamper_each_hashed_field_detected(self):
        rng = random.Random(5)
        for field in HASHED_FIELDS:
            db = self._db_with_rows(rng, 20)
            db.conn.execute("DROP TRIGGER trg_observations_no_update")
            db.conn.execute(
                f"UPDATE observations SET {field} = 'tampered' WHERE id = 10")
            db.conn.commit()
            ok, _, bad = db.verify_hash_chain()
            self.assertFalse(ok, field)
            self.assertEqual(bad, 10, field)

    def test_middle_row_deletion_detected(self):
        rng = random.Random(6)
        db = self._db_with_rows(rng, 20)
        db.conn.execute("DROP TRIGGER trg_observations_no_delete")
        db.conn.execute("DELETE FROM observations WHERE id = 10")
        db.conn.commit()
        ok, _, bad = db.verify_hash_chain()
        self.assertFalse(ok)
        self.assertEqual(bad, 11)


if __name__ == "__main__":
    unittest.main()
