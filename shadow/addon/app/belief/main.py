"""Process entry point: Node consumer shim <-> Python inference over JSONL.

Design: files/phase3-shadow-mode-design.md sections 1.3, 6, 8
(Node consumer shim + Python inference inside the add-on).

Protocol (one JSON object per line):

  shim -> Python
    {"type":"observation","entity_id":str,"state":str,
     "last_changed":str|null,"received_utc":str,
     "source":"subscribe"|"snapshot"|"history","attributes":{}}
     (optional pass-through: last_updated / last_reported / context_id)
    {"type":"history","entity_id":str,"points":[{"t":str,"state":str}]}
    {"type":"status","subscription_state":"connected"|"disconnected"|
     "awaiting_approval"|"error"|"unconfigured","detail":str,
     "consumer_public_key":str|null}
     (the shim also re-emits the current status every 60 s as a
     heartbeat with "heartbeat":true and a monotonic "heartbeat_seq",
     so a silent-but-connected observation path is distinguishable
     from a dead one; see guard.py)

  Python -> shim
    {"type":"belief_update","payload_json":"<canonical JSON string>"}
    The payload travels as the exact string Python generated (see
    engine.canonical_payload_json); that string, not a re-serialization of
    the parsed object, is the downstream signature target, so Python/Node
    number-formatting differences cannot break verification. The payload
    contract itself (version 1) is unchanged.
    {"type":"backfill_request","start_utc":str,"end_utc":str}
    {"type":"shutdown"}

Startup: open the extension DB, register the model version, read back the
last 7 days of observations, record a restart gap if the previous run left
one, and replay minute ticks to warm the filters (past beliefs are not
re-appended). A transition into ``connected`` (reconnect, or first connect
after a restart gap) emits a ``backfill_request`` from the last known event.

Ticks fire on minute boundaries (``BELIEF_TICK_SECONDS``, default 60;
smaller values align to epoch multiples for tests). If the shim exits, this
process exits non-zero so the supervisor restarts the add-on; shadow mode
failing closed is the designed behaviour (design section 6).

Environment:
  BELIEF_DATA_DIR      default /data
  BELIEF_SHIM_CMD      default "node /app/consumer/dist/shim.mjs"
  BELIEF_TICK_SECONDS  default 60
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:  # package import (python -m belief.main, tests)
    from . import __version__ as ADDON_VERSION
    from .db import BeliefDB, fmt_utc, parse_utc
    from .engine import BeliefEngine, canonical_payload_json
    from .phantom_phase1a import load_config
except ImportError:  # direct module import (python belief/main.py)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from db import BeliefDB, fmt_utc, parse_utc  # type: ignore
    from engine import BeliefEngine, canonical_payload_json  # type: ignore
    from phantom_phase1a import load_config  # type: ignore

    ADDON_VERSION = "0.3.0"

READBACK_DAYS = 7
# A previous health tick older than this at startup counts as a restart gap.
RESTART_GAP_MIN_SECONDS = 120


def _floor_minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def _format_fingerprint(public_key_b64url: str) -> str | None:
    """SHA-256 fingerprint, same grouping as the companion config flow."""
    import base64
    import hashlib

    try:
        raw = base64.urlsafe_b64decode(
            public_key_b64url + "=" * (-len(public_key_b64url) % 4)
        )
    except Exception:
        return None
    if len(raw) != 32:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    groups = [digest[i : i + 4] for i in range(0, len(digest), 4)]
    lines = [" ".join(groups[i : i + 8]) for i in range(0, len(groups), 8)]
    return " / ".join(lines)


class BeliefService:
    """Message handling + ticking, independent of the subprocess plumbing
    so tests can drive it directly (manual tick)."""

    def __init__(self, db: BeliefDB, engine: BeliefEngine):
        self.db = db
        self.engine = engine
        self.subscription_state = "unconfigured"
        self.status_detail = ""
        self.consumer_public_key: str | None = None
        self._disconnected_since: datetime | None = None
        self._ever_connected = False
        # Last shim-message receipt: observation-path liveness for the
        # freshness guard. Any shim message (observation, history,
        # status, heartbeat) confirms the path is alive; a quiet room
        # stays fresh via the 60 s heartbeat alone.
        self.last_liveness_utc: datetime | None = None

    # -- startup -------------------------------------------------------------
    def warm_up(self, now: datetime | None = None) -> dict:
        """Read back 7 days, record a restart gap, replay to warm filters."""
        now = now or datetime.now(timezone.utc)
        rows = self.db.recent_observations(days=READBACK_DAYS, now=now)
        self.engine.load_readback(rows)

        gap_recorded = False
        last_tick = self.db.last_health_tick_utc()
        if last_tick is not None:
            gap_start = parse_utc(last_tick)
            if (now - gap_start).total_seconds() > RESTART_GAP_MIN_SECONDS:
                self.engine.record_gap(gap_start, now, reason="restart")
                gap_recorded = True

        replayed = 0
        if rows:
            window_start = _floor_minute(now - timedelta(days=READBACK_DAYS))
            first_tick = self.db.first_health_tick_utc()
            if first_tick is not None and last_tick is not None:
                # Replay exactly the recorded tick range (bounded by the
                # read-back window) so the filters land in the same state
                # the previous run left them; the next live tick continues
                # from there.
                start = max(window_start, _floor_minute(parse_utc(first_tick)))
                end = _floor_minute(parse_utc(last_tick))
                if start <= end:
                    # "connected" replays the recorded states as observed.
                    replayed = self.engine.replay(start, end)
                # Minutes after the last recorded tick were a restart gap:
                # warm through them as unknown (disconnected) ticks, which
                # freeze occupancy and widen intervals, instead of letting
                # the stale carry-forward state act as current evidence.
                gap_start = max(
                    window_start,
                    _floor_minute(parse_utc(last_tick)) + timedelta(minutes=1),
                )
                gap_end = _floor_minute(now) - timedelta(minutes=1)
                if gap_start <= gap_end:
                    replayed += self.engine.replay(
                        gap_start, gap_end, subscription_state="disconnected"
                    )
            else:
                earliest = min(
                    parse_utc(r["last_changed_utc"] or r["received_utc"])
                    for r in rows
                )
                start = max(window_start, _floor_minute(earliest))
                end = _floor_minute(now) - timedelta(minutes=1)
                if start <= end:
                    replayed = self.engine.replay(start, end)
        return {
            "readback_rows": len(rows),
            "replayed_ticks": replayed,
            "restart_gap_recorded": gap_recorded,
        }

    # -- shim -> Python --------------------------------------------------------
    def handle_message(
        self, msg: dict, now: datetime | None = None
    ) -> list[dict]:
        """Consume one shim message; return outbound messages to send."""
        now = now or datetime.now(timezone.utc)
        self.last_liveness_utc = now
        kind = msg.get("type")
        if kind == "observation":
            self.engine.ingest_observation(
                entity_id=str(msg["entity_id"]),
                state=str(msg["state"]),
                received_utc=msg.get("received_utc") or now,
                source=str(msg.get("source") or "subscribe"),
                last_changed=msg.get("last_changed"),
                last_updated=msg.get("last_updated"),
                last_reported=msg.get("last_reported"),
                attributes=msg.get("attributes") or None,
                context_id=msg.get("context_id"),
            )
            return []
        if kind == "history":
            self.engine.ingest_history(
                entity_id=str(msg["entity_id"]),
                points=list(msg.get("points") or []),
                received_utc=now,
                source="history",
            )
            return []
        if kind == "status":
            return self._handle_status(msg, now)
        print(f"belief: ignoring unknown shim message type {kind!r}",
              file=sys.stderr)
        return []

    def _handle_status(self, msg: dict, now: datetime) -> list[dict]:
        new_state = str(msg.get("subscription_state") or "error")
        self.status_detail = str(msg.get("detail") or "")
        if msg.get("consumer_public_key") is not None:
            public_key = str(msg["consumer_public_key"])
            if public_key != self.consumer_public_key:
                self.consumer_public_key = public_key
                # Pairing surface: the public key is not a secret, and the
                # companion config flow needs it. Log it (with the same
                # fingerprint format the config flow shows) so the owner
                # can copy it from the add-on log. The private key never
                # leaves /data and is never logged.
                print(
                    "belief: consumer public key for companion pairing: "
                    f"{public_key}",
                    file=sys.stderr,
                )
                fingerprint = _format_fingerprint(public_key)
                if fingerprint:
                    print(
                        f"belief: consumer key fingerprint: {fingerprint}",
                        file=sys.stderr,
                    )
        prev_state = self.subscription_state
        self.subscription_state = new_state
        outbound: list[dict] = []

        if new_state != "connected" and prev_state == "connected":
            self._disconnected_since = now
        if new_state == "connected" and prev_state != "connected":
            # Reconnect (or first connect after a restart): record the gap
            # and ask the shim to backfill it from grant history. The gap
            # row stays recovered=0; a later append-only row can mark
            # recovery once history actually covers the interval.
            if self._disconnected_since is not None:
                self.engine.record_gap(
                    self._disconnected_since, now, reason="disconnect"
                )
                self._disconnected_since = None
            start = self.engine.last_event_utc
            if start is None:
                start = now - timedelta(days=READBACK_DAYS)
            if self._ever_connected or self.engine.last_event_utc is not None:
                outbound.append({
                    "type": "backfill_request",
                    "start_utc": fmt_utc(start),
                    "end_utc": fmt_utc(now),
                })
            self._ever_connected = True
        return outbound

    # -- tick ------------------------------------------------------------------
    def tick(self, tick_utc: datetime | None = None) -> dict:
        """One recorded tick; returns the belief_update message to send."""
        t = _floor_minute(tick_utc or datetime.now(timezone.utc))
        liveness_age_sec = (
            None
            if self.last_liveness_utc is None
            else max(0.0, (t - self.last_liveness_utc).total_seconds())
        )
        payload = self.engine.tick(
            t,
            subscription_state=self.subscription_state,
            record=True,
            liveness_age_sec=liveness_age_sec,
        )
        return {
            "type": "belief_update",
            "payload_json": canonical_payload_json(payload),
        }


def _next_tick_boundary(now_epoch: float, tick_seconds: float) -> float:
    return (int(now_epoch // tick_seconds) + 1) * tick_seconds


def run(
    data_dir: str | Path,
    shim_cmd: str,
    tick_seconds: float = 60.0,
    max_ticks: int | None = None,
    now_fn=None,
) -> int:
    """Run the add-on process. ``max_ticks`` is a test hook."""
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    db = BeliefDB(data_dir / "belief.db")
    integrity = db.integrity_check()
    if integrity != "ok":
        # Design section 6: corrupted DB -> stop writing, preserve, report.
        print(f"belief: DB integrity_check failed: {integrity}",
              file=sys.stderr)
        db.close()
        return 2
    config = load_config()
    db.register_model_version(
        config["model_version"], config, code_version=ADDON_VERSION,
        note="Phase 3 shadow mode; scenario envelope, not credal bounds",
    )
    engine = BeliefEngine(db, config)
    service = BeliefService(db, engine)
    info = service.warm_up(now_fn())
    print(f"belief: warm-up {info}", file=sys.stderr)

    shim = subprocess.Popen(
        shlex.split(shim_cmd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    lines: queue.Queue = queue.Queue()

    def _reader() -> None:
        assert shim.stdout is not None
        for line in shim.stdout:
            lines.put(line)
        lines.put(None)  # EOF sentinel

    threading.Thread(target=_reader, daemon=True).start()

    stopping = threading.Event()

    def _on_signal(signum, frame):  # noqa: ARG001
        stopping.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass  # not main thread (tests)

    def _send(msg: dict) -> bool:
        try:
            assert shim.stdin is not None
            shim.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            shim.stdin.flush()
            return True
        except (BrokenPipeError, OSError):
            return False

    exit_code = 0
    ticks_done = 0
    next_tick = _next_tick_boundary(time.time(), tick_seconds)
    try:
        while not stopping.is_set():
            timeout = max(0.0, next_tick - time.time())
            try:
                line = lines.get(timeout=timeout)
            except queue.Empty:
                line = ""
            if line is None:  # shim exited
                print("belief: shim exited; stopping", file=sys.stderr)
                exit_code = 1
                break
            if line.strip():
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    print(f"belief: bad JSONL from shim: {line!r}",
                          file=sys.stderr)
                    continue
                for outbound in service.handle_message(msg, now_fn()):
                    if not _send(outbound):
                        exit_code = 1
                        stopping.set()
                        break
                continue
            if time.time() >= next_tick:
                tick_time = datetime.fromtimestamp(next_tick, timezone.utc)
                if not _send(service.tick(tick_time)):
                    exit_code = 1
                    break
                ticks_done += 1
                next_tick = _next_tick_boundary(time.time(), tick_seconds)
                if max_ticks is not None and ticks_done >= max_ticks:
                    break
    finally:
        try:
            engine.close_open_episodes(now_fn())
        except Exception as exc:  # never mask the shutdown path
            print(f"belief: episode flush failed: {exc}", file=sys.stderr)
        if shim.poll() is None:
            _send({"type": "shutdown"})
            try:
                shim.wait(timeout=5)
            except subprocess.TimeoutExpired:
                shim.terminate()
                try:
                    shim.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    shim.kill()
        for pipe in (shim.stdin, shim.stdout):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass
        db.close()
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("BELIEF_DATA_DIR", "/data"),
    )
    parser.add_argument(
        "--shim-cmd",
        default=os.environ.get(
            "BELIEF_SHIM_CMD", "node /app/consumer/dist/shim.mjs"
        ),
    )
    parser.add_argument(
        "--tick-seconds",
        type=float,
        default=float(os.environ.get("BELIEF_TICK_SECONDS", "60")),
    )
    parser.add_argument("--max-ticks", type=int, default=None,
                        help="test hook: exit after N ticks")
    args = parser.parse_args(argv)
    return run(args.data_dir, args.shim_cmd, args.tick_seconds, args.max_ticks)


if __name__ == "__main__":
    raise SystemExit(main())
