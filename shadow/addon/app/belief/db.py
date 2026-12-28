"""Append-only SQLite extension DB for Phase 3 shadow mode.

Design: files/phase3-shadow-mode-design.md section 2.

- Nine tables from section 2.1: observations, gaps, model_versions, beliefs,
  decisions, interventions, labels, episodes, health.
- WAL mode. All timestamps stored as UTC ISO-8601 with fixed microsecond
  precision (``...Z``) so lexicographic order matches chronological order.
  ``last_updated_utc`` / ``last_reported_utc`` / ``context_id`` are nullable:
  the Varco state payload carries only ``last_changed`` (design section 8).
- Append-only is enforced in the DB itself: every table has BEFORE UPDATE
  and BEFORE DELETE triggers that abort. Corrections are new rows.
  Retention-period deletion (design section 2.3, 2-year案) is NOT implemented
  yet; when it is, it must be a separate, recorded procedure that drops the
  triggers inside its own transaction -- normal code paths can never delete.
- ``observations`` carries a prev_hash/row_hash SHA-256 chain so missing or
  altered rows are detectable (input-identity check for re-inference, not a
  tamper-proof ledger against someone who can rewrite the whole file).
- Belief intervals are scenario envelopes, not proven credal bounds; the
  column names keep the phase1a ``_L``/``_U`` wording and the payload /
  entity layer must say so (design section 3).

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

GENESIS_HASH = "0" * 64

TABLES = (
    "observations",
    "gaps",
    "model_versions",
    "beliefs",
    "decisions",
    "interventions",
    "labels",
    "episodes",
    "health",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL,
    state TEXT NOT NULL,
    attributes_json TEXT,
    last_changed_utc TEXT,
    last_updated_utc TEXT,
    last_reported_utc TEXT,
    received_utc TEXT NOT NULL,
    source TEXT NOT NULL,
    context_id TEXT,
    prev_hash TEXT NOT NULL,
    row_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_observations_received
    ON observations (received_utc);
CREATE INDEX IF NOT EXISTS idx_observations_entity_changed
    ON observations (entity_id, last_changed_utc);

CREATE TABLE IF NOT EXISTS gaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    reason TEXT NOT NULL,
    recovered INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS model_versions (
    version TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    code_version TEXT,
    created_utc TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS beliefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tick_utc TEXT NOT NULL,
    target TEXT NOT NULL,
    room_L REAL NOT NULL,
    room_U REAL NOT NULL,
    target_L REAL NOT NULL,
    target_U REAL NOT NULL,
    ghost_L REAL NOT NULL,
    ghost_U REAL NOT NULL,
    misattribution_L REAL NOT NULL,
    misattribution_U REAL NOT NULL,
    fault_probs_json TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    model_version TEXT NOT NULL,
    input_watermark INTEGER
);
CREATE INDEX IF NOT EXISTS idx_beliefs_tick ON beliefs (tick_utc, target);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tick_utc TEXT NOT NULL,
    use_case TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    thresholds_json TEXT NOT NULL,
    belief_id INTEGER REFERENCES beliefs (id)
);
CREATE INDEX IF NOT EXISTS idx_decisions_tick ON decisions (tick_utc, use_case);

CREATE TABLE IF NOT EXISTS interventions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tick_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    belief_id INTEGER REFERENCES beliefs (id),
    result TEXT
);

CREATE TABLE IF NOT EXISTS labels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    target TEXT NOT NULL,
    label TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence REAL,
    note TEXT,
    created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    peak_ghost_L REAL,
    label_id INTEGER REFERENCES labels (id)
);

CREATE TABLE IF NOT EXISTS health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tick_utc TEXT NOT NULL,
    subscription_state TEXT NOT NULL,
    last_event_utc TEXT,
    db_size INTEGER,
    model_version TEXT NOT NULL,
    addon_version TEXT NOT NULL
);
"""


def parse_utc(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp (``Z`` or offset) into aware UTC."""
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_utc(value: str | datetime | None) -> str | None:
    """Normalize to fixed-precision UTC ISO-8601 (``...ffffffZ``)."""
    if value is None:
        return None
    return parse_utc(value).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def config_hash(config: dict) -> str:
    return hashlib.sha256(_canonical_json(config).encode("utf-8")).hexdigest()


class BeliefDB:
    """Append-only extension DB. One instance per process; not thread-safe
    beyond sqlite3's own locking (the engine is single-threaded)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(_SCHEMA)
        self._install_append_only_triggers()
        self.conn.commit()

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "BeliefDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _install_append_only_triggers(self) -> None:
        for table in TABLES:
            for op in ("UPDATE", "DELETE"):
                self.conn.execute(
                    f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_{op.lower()} "
                    f"BEFORE {op} ON {table} BEGIN "
                    f"SELECT RAISE(ABORT, 'append-only: {op} on {table} is forbidden'); "
                    f"END"
                )

    def integrity_check(self) -> str:
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return row[0] if row else "unknown"

    def journal_mode(self) -> str:
        return self.conn.execute("PRAGMA journal_mode").fetchone()[0]

    def db_size_bytes(self) -> int:
        page_count = self.conn.execute("PRAGMA page_count").fetchone()[0]
        page_size = self.conn.execute("PRAGMA page_size").fetchone()[0]
        return int(page_count) * int(page_size)

    def table_count(self, table: str) -> int:
        if table not in TABLES:
            raise ValueError(f"unknown table: {table}")
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # -- observations (hash-chained) ---------------------------------------
    @staticmethod
    def _observation_hash(prev_hash: str, fields: dict) -> str:
        payload = {"prev_hash": prev_hash, **fields}
        return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()

    def insert_observation(
        self,
        entity_id: str,
        state: str,
        received_utc: str | datetime,
        source: str,
        last_changed_utc: str | datetime | None = None,
        last_updated_utc: str | datetime | None = None,
        last_reported_utc: str | datetime | None = None,
        attributes: dict | None = None,
        context_id: str | None = None,
    ) -> int:
        fields = {
            "entity_id": entity_id,
            "state": state,
            "attributes_json": (
                _canonical_json(attributes) if attributes is not None else None
            ),
            "last_changed_utc": fmt_utc(last_changed_utc),
            "last_updated_utc": fmt_utc(last_updated_utc),
            "last_reported_utc": fmt_utc(last_reported_utc),
            "received_utc": fmt_utc(received_utc),
            "source": source,
            "context_id": context_id,
        }
        # BEGIN IMMEDIATE so prev_hash read + insert are atomic even if a
        # second writer ever appears; the chain must never fork.
        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            row = cur.execute(
                "SELECT row_hash FROM observations ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = row[0] if row else GENESIS_HASH
            row_hash = self._observation_hash(prev_hash, fields)
            cur.execute(
                "INSERT INTO observations (entity_id, state, attributes_json,"
                " last_changed_utc, last_updated_utc, last_reported_utc,"
                " received_utc, source, context_id, prev_hash, row_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fields["entity_id"],
                    fields["state"],
                    fields["attributes_json"],
                    fields["last_changed_utc"],
                    fields["last_updated_utc"],
                    fields["last_reported_utc"],
                    fields["received_utc"],
                    fields["source"],
                    fields["context_id"],
                    prev_hash,
                    row_hash,
                ),
            )
            obs_id = cur.lastrowid
            self.conn.commit()
            return int(obs_id)
        except BaseException:
            self.conn.rollback()
            raise

    def observation_exists(
        self, entity_id: str, last_changed_utc: str | datetime, state: str
    ) -> bool:
        """True if this exact (entity, last_changed, state) is already stored.

        Used to make history/backfill ingestion idempotent; live
        subscribe/snapshot events are always appended as received.
        """
        row = self.conn.execute(
            "SELECT 1 FROM observations WHERE entity_id = ?"
            " AND last_changed_utc = ? AND state = ? LIMIT 1",
            (entity_id, fmt_utc(last_changed_utc), state),
        ).fetchone()
        return row is not None

    def verify_hash_chain(self) -> tuple[bool, int, int | None]:
        """Return (ok, rows_checked, first_bad_id)."""
        prev_hash = GENESIS_HASH
        checked = 0
        for row in self.conn.execute(
            "SELECT * FROM observations ORDER BY id ASC"
        ):
            checked += 1
            if row["prev_hash"] != prev_hash:
                return (False, checked, int(row["id"]))
            fields = {
                "entity_id": row["entity_id"],
                "state": row["state"],
                "attributes_json": row["attributes_json"],
                "last_changed_utc": row["last_changed_utc"],
                "last_updated_utc": row["last_updated_utc"],
                "last_reported_utc": row["last_reported_utc"],
                "received_utc": row["received_utc"],
                "source": row["source"],
                "context_id": row["context_id"],
            }
            if self._observation_hash(prev_hash, fields) != row["row_hash"]:
                return (False, checked, int(row["id"]))
            prev_hash = row["row_hash"]
        return (True, checked, None)

    def max_observation_id(self) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM observations"
        ).fetchone()
        return int(row[0])

    def last_observation_received_utc(self) -> str | None:
        row = self.conn.execute(
            "SELECT MAX(received_utc) FROM observations"
        ).fetchone()
        return row[0]

    def observations_since(
        self,
        since_utc: str | datetime,
        until_utc: str | datetime | None = None,
    ) -> list[dict]:
        """Observations whose effective time is >= since, in id order.

        Effective time is last_changed when present, else received_utc --
        the same convention the engine uses for its timelines, so a state
        that began before the window but was received inside it (snapshot
        after restart) is still read back.
        """
        sql = (
            "SELECT * FROM observations"
            " WHERE COALESCE(last_changed_utc, received_utc) >= ?"
            "    OR received_utc >= ?"
        )
        params: list = [fmt_utc(since_utc), fmt_utc(since_utc)]
        if until_utc is not None:
            sql += " AND COALESCE(last_changed_utc, received_utc) <= ?"
            params.append(fmt_utc(until_utc))
        sql += " ORDER BY id ASC"
        return [dict(r) for r in self.conn.execute(sql, params)]

    def recent_observations(
        self, days: float = 7, now: str | datetime | None = None
    ) -> list[dict]:
        """Restart read-back: the last ``days`` of observations."""
        end = parse_utc(now) if now is not None else datetime.now(timezone.utc)
        return self.observations_since(end - timedelta(days=days), end)

    # -- other tables --------------------------------------------------------
    def insert_gap(
        self,
        start_utc: str | datetime,
        end_utc: str | datetime,
        reason: str,
        entity_id: str | None = None,
        recovered: bool = False,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO gaps (entity_id, start_utc, end_utc, reason, recovered)"
            " VALUES (?, ?, ?, ?, ?)",
            (entity_id, fmt_utc(start_utc), fmt_utc(end_utc), reason,
             1 if recovered else 0),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def register_model_version(
        self,
        version: str,
        config: dict,
        code_version: str | None = None,
        note: str | None = None,
        created_utc: str | datetime | None = None,
    ) -> bool:
        """Insert the model version if new. Returns True if inserted.

        Same version + same config hash is a no-op (restart). Same version
        with a *different* config is an error: bump the version instead of
        rewriting history (append-only).
        """
        digest = config_hash(config)
        row = self.conn.execute(
            "SELECT config_hash FROM model_versions WHERE version = ?",
            (version,),
        ).fetchone()
        if row is not None:
            if row[0] != digest:
                raise ValueError(
                    f"model_version {version!r} already registered with a "
                    "different config; bump the version"
                )
            return False
        self.conn.execute(
            "INSERT INTO model_versions"
            " (version, config_json, config_hash, code_version, created_utc, note)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                version,
                _canonical_json(config),
                digest,
                code_version,
                fmt_utc(created_utc or datetime.now(timezone.utc)),
                note,
            ),
        )
        self.conn.commit()
        return True

    def insert_belief(
        self,
        tick_utc: str | datetime,
        target: str,
        room: tuple[float, float],
        target_interval: tuple[float, float],
        ghost: tuple[float, float],
        misattribution: tuple[float, float],
        fault_probs: dict[str, tuple[float, float]],
        decision: str,
        reason: str,
        model_version: str,
        input_watermark: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO beliefs (tick_utc, target, room_L, room_U,"
            " target_L, target_U, ghost_L, ghost_U,"
            " misattribution_L, misattribution_U, fault_probs_json,"
            " decision, reason, model_version, input_watermark)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fmt_utc(tick_utc),
                target,
                room[0], room[1],
                target_interval[0], target_interval[1],
                ghost[0], ghost[1],
                misattribution[0], misattribution[1],
                _canonical_json(
                    {k: [v[0], v[1]] for k, v in fault_probs.items()}
                ),
                decision,
                reason,
                model_version,
                input_watermark,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_decision(
        self,
        tick_utc: str | datetime,
        use_case: str,
        recommendation: str,
        thresholds: dict,
        belief_id: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO decisions"
            " (tick_utc, use_case, recommendation, thresholds_json, belief_id)"
            " VALUES (?, ?, ?, ?, ?)",
            (fmt_utc(tick_utc), use_case, recommendation,
             _canonical_json(thresholds), belief_id),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_intervention(
        self,
        tick_utc: str | datetime,
        actor: str,
        action: str,
        target: str | None = None,
        belief_id: int | None = None,
        result: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO interventions"
            " (tick_utc, actor, action, target, belief_id, result)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (fmt_utc(tick_utc), actor, action, target, belief_id, result),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_label(
        self,
        start_utc: str | datetime,
        end_utc: str | datetime,
        target: str,
        label: str,
        source: str,
        confidence: float | None = None,
        note: str | None = None,
        created_utc: str | datetime | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO labels (start_utc, end_utc, target, label, source,"
            " confidence, note, created_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fmt_utc(start_utc), fmt_utc(end_utc), target, label, source,
                confidence, note,
                fmt_utc(created_utc or datetime.now(timezone.utc)),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_episode(
        self,
        kind: str,
        target: str,
        start_utc: str | datetime,
        end_utc: str | datetime,
        peak_ghost_L: float | None = None,
        label_id: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO episodes"
            " (kind, target, start_utc, end_utc, peak_ghost_L, label_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (kind, target, fmt_utc(start_utc), fmt_utc(end_utc),
             peak_ghost_L, label_id),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def insert_health(
        self,
        tick_utc: str | datetime,
        subscription_state: str,
        model_version: str,
        addon_version: str,
        last_event_utc: str | datetime | None = None,
        db_size: int | None = None,
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO health (tick_utc, subscription_state, last_event_utc,"
            " db_size, model_version, addon_version)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                fmt_utc(tick_utc), subscription_state, fmt_utc(last_event_utc),
                self.db_size_bytes() if db_size is None else db_size,
                model_version, addon_version,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def last_health_tick_utc(self) -> str | None:
        row = self.conn.execute("SELECT MAX(tick_utc) FROM health").fetchone()
        return row[0]

    def first_health_tick_utc(self) -> str | None:
        row = self.conn.execute("SELECT MIN(tick_utc) FROM health").fetchone()
        return row[0]

    def rows(self, table: str, limit: int | None = None) -> list[dict]:
        """Read helper for tests / audit tooling (not used by the engine)."""
        if table not in TABLES:
            raise ValueError(f"unknown table: {table}")
        order = "version" if table == "model_versions" else "id"
        sql = f"SELECT * FROM {table} ORDER BY {order} ASC"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        return [dict(r) for r in self.conn.execute(sql)]
