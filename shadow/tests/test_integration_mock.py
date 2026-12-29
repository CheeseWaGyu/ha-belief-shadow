#!/usr/bin/env python3
"""End-to-end mock flow test for Phase 3 shadow mode.

Covers the whole local pipeline with no HA and no real bridge:

    mock observations -> BeliefService/engine -> extension DB rows
    -> belief_update (payload_json) -> Node shim (mock mode, real Ed25519
    signing) -> HTTP POST to a local receiver -> companion belief_state
    verification (signature, seq, freshness) -> accepted belief

Also checks that an unavailable target yields abstain (never absent) in
the published payload, and that a tampered payload_json is rejected.

Run from shadow/:  python3 -m unittest discover -s tests -p 'test_integration*'
Requires node on PATH and the bundled shim at addon/app/consumer/dist/shim.mjs
(build with addon/app/consumer/build.mjs; see README).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SHADOW = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SHADOW / "addon" / "app"))
sys.path.insert(
    0, str(SHADOW / "companion" / "custom_components" / "belief_shadow")
)

import belief_state as bs  # noqa: E402
from belief.db import BeliefDB  # noqa: E402
from belief.engine import BeliefEngine, entity_id_for_sensor  # noqa: E402
from belief.main import BeliefService  # noqa: E402

SHIM = SHADOW / "addon" / "app" / "consumer" / "dist" / "shim.mjs"


def floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


class Receiver:
    """Local stand-in for the companion integration's POST /belief view."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                outer.bodies.append(self.rfile.read(length))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "Receiver":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()


@unittest.skipUnless(shutil.which("node"), "node not on PATH")
@unittest.skipUnless(SHIM.exists(), "bundled shim missing; run build.mjs")
class MockFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = BeliefDB(Path(self.tmp.name) / "belief.sqlite3")
        self.addCleanup(self.db.close)
        self.engine = BeliefEngine(self.db)
        self.service = BeliefService(self.db, self.engine)
        self.service.subscription_state = "connected"
        self.now = floor_minute(datetime.now(timezone.utc))

    def feed(self, sensor: int, state: str, at: datetime) -> None:
        self.service.handle_message(
            {
                "type": "observation",
                "entity_id": entity_id_for_sensor(sensor),
                "state": state,
                "last_changed": at.isoformat(),
                "received_utc": at.isoformat(),
                "source": "subscribe",
                "attributes": {},
            },
            now=at,
        )

    def run_scenario(self) -> dict:
        """40 minutes: balcony ON, support active only for the first 5."""
        start = self.now - timedelta(minutes=40)
        for sensor in range(1, 12):
            self.feed(sensor, "off", start)
        self.feed(4, "on", start)   # balcony target
        self.feed(2, "on", start)   # support zone
        self.feed(1, "on", start)   # whole room (recorded, not evidence)
        message = None
        for minute in range(1, 41):
            at = start + timedelta(minutes=minute)
            if minute == 5:
                self.feed(2, "off", at)
            # Shim 60 s heartbeat keeps the observation path fresh
            # (addon 0.3.0 freshness guard) during the quiet stretch.
            self.service.handle_message(
                {"type": "status", "subscription_state": "connected",
                 "detail": "", "consumer_public_key": None,
                 "heartbeat": True, "heartbeat_seq": minute},
                now=at,
            )
            message = self.service.tick(at)
        assert message is not None
        return message

    def test_mock_flow_end_to_end(self) -> None:
        message = self.run_scenario()
        payload = json.loads(message["payload_json"])

        # DB side: observations, beliefs, decisions, health were appended.
        self.assertGreater(self.db.table_count("observations"), 0)
        self.assertEqual(self.db.table_count("beliefs"), 80)   # 40 ticks x 2 zones
        self.assertEqual(self.db.table_count("health"), 40)
        self.assertGreater(self.db.table_count("decisions"), 0)
        ok, checked, _bad = self.db.verify_hash_chain()
        self.assertTrue(ok)
        self.assertGreater(checked, 0)

        # Payload side: uncorroborated balcony ON must not read as absent.
        balcony = payload["zones"]["balcony"]
        self.assertIn(balcony["decision"], ("suspect", "abstain", "present"))
        self.assertNotEqual(balcony["decision"], "absent")
        for zone in payload["zones"].values():
            for key in ("room", "target", "ghost", "misattribution"):
                lo, hi = zone[key]
                self.assertTrue(0.0 <= lo <= hi <= 1.0, (key, lo, hi))

        # Shim side: real signing + POST, companion side: verification.
        with Receiver() as receiver:
            env = {
                **os.environ,
                "BELIEF_SHIM_MOCK": "1",
                "BELIEF_DATA_DIR": self.tmp.name,
                "BELIEF_HA_PORT": str(receiver.port),
            }
            proc = subprocess.Popen(
                ["node", str(SHIM)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            try:
                proc.stdin.write(json.dumps(message) + "\n")
                proc.stdin.write(json.dumps({"type": "shutdown"}) + "\n")
                proc.stdin.flush()
                proc.wait(timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()

            self.assertEqual(len(receiver.bodies), 1)
            envelope = json.loads(receiver.bodies[0])
            # The signed string must be byte-identical to what Python sent.
            self.assertEqual(envelope["payload_json"], message["payload_json"])

            public_key = bs.parse_public_key(envelope["consumer_public_key"])
            store = bs.BeliefStore(expected_public_key=public_key)
            accepted = store.accept(envelope, datetime.now(timezone.utc))
            self.assertEqual(accepted.seq, payload["seq"])
            self.assertIsNotNone(store.fresh_belief(datetime.now(timezone.utc)))

            # Tampering with the signed string must be rejected.
            tampered = dict(envelope)
            tampered["payload_json"] = envelope["payload_json"].replace(
                '"decision":"suspect"', '"decision":"absent"'
            ).replace('"decision":"abstain"', '"decision":"absent"')
            if tampered["payload_json"] == envelope["payload_json"]:
                tampered["payload_json"] = envelope["payload_json"] + " "
            with self.assertRaises(bs.BeliefValidationError) as ctx:
                store.accept(tampered, datetime.now(timezone.utc))
            self.assertEqual(ctx.exception.code, "signature_mismatch")

    def test_unavailable_target_abstains_never_absent(self) -> None:
        start = self.now - timedelta(minutes=10)
        for sensor in range(1, 12):
            self.feed(sensor, "off", start)
        self.feed(4, "unavailable", start)
        self.feed(9, "unavailable", start)
        message = None
        for minute in range(1, 11):
            message = self.service.tick(start + timedelta(minutes=minute))
        payload = json.loads(message["payload_json"])
        for zone in payload["zones"].values():
            self.assertEqual(zone["decision"], "abstain")
            self.assertFalse(zone["suspect"])


if __name__ == "__main__":
    unittest.main()
