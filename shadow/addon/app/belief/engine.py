"""Live engine for Phase 3 shadow mode: observations in, belief payload out.

Design: files/phase3-shadow-mode-design.md sections 1.3, 2, 3, 5.2, 6;
use-case recommendations follow phase1a-abstain-analysis-2026-12-27.md
section 3 (用途別提案).

Behaviour notes:

- Observation events are appended to the extension DB as received and folded
  into per-sensor Timelines. Inference runs on a 1-minute tick, not per
  event (section 1.3).
- The per-tick Observation construction replicates phase1a
  ``build_observations`` exactly (same window (t-60s, t], same
  uncorroborated counter rule; the counter is engine state). One deliberate
  deviation: when the subscription is not ``connected`` the target state is
  forced to ``unknown`` for that tick -- a stale carry-forward state during
  a disconnect must not become absent evidence (section 6: gaps are
  ``unknown``, never ``off``; failures fall toward "no decision").
- unavailable/unknown is never absent evidence (phase1a property, kept):
  occupancy transition frozen, interval widened, decision ``abstain``.
- Every recorded tick appends beliefs (per zone), decisions (per zone x
  use case: notify / light_hold / vacuum_gate / ai_context) and one health
  row, and returns the belief-update payload (contract version 1).
- Warm-up replay (``replay`` / ``tick(record=False)``) advances the filters
  without appending beliefs/decisions/health/episodes, so a restart does
  not duplicate history. Episode tracking still runs during replay, so an
  episode that is still open at the first live tick is recorded with its
  true start when it completes.
- Episodes (suspect / abstain_long / unavailable) are appended when they
  complete. ``abstain_long`` counts abstain with a *known* target state
  only; unavailable runs get their own kind and are not double-counted.
  Still-open episodes are not written unless ``close_open_episodes`` is
  called (clean shutdown).
"""

from __future__ import annotations

import bisect
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

try:  # package import (python -m belief.main, tests)
    from . import __version__ as ADDON_VERSION
    from .db import BeliefDB, fmt_utc, parse_utc
    from .guard import GuardInputs, apply_guards
    from .phantom_phase1a import (
        ENTITY_PREFIX,
        FAULTS,
        Event,
        Observation,
        ScenarioFilter,
        Timeline,
        _envelope,
        _widen,
        decide,
        load_config,
    )
except ImportError:  # direct module import (python belief/main.py)
    from db import BeliefDB, fmt_utc, parse_utc  # type: ignore
    from guard import GuardInputs, apply_guards  # type: ignore
    from phantom_phase1a import (  # type: ignore
        ENTITY_PREFIX,
        FAULTS,
        Event,
        Observation,
        ScenarioFilter,
        Timeline,
        _envelope,
        _widen,
        decide,
        load_config,
    )

    ADDON_VERSION = "0.3.0"

USE_CASES = ("notify", "light_hold", "vacuum_gate", "ai_context")

# Abstain-analysis 用途別提案: 不在消灯の保留は裏付け停止後30分を上限とする。
LIGHT_HOLD_CAP_MINUTES = 30.0
# Episode kind `abstain_long`: at/above this many consecutive abstain minutes
# (known target state). Design does not fix the number; 30 min matches the
# light-hold cap and is well above the normal-day abstain median (10-13 min).
ABSTAIN_LONG_MINUTES = 30
# Parallel recording of the 20-minute suspect variant (abstain analysis:
# 影モードで20分/30分を並行記録して比較する). Recommendation stays at 30.
NOTIFY_PARALLEL_UNCORROBORATED_MINUTES = 20
# Outward epsilon widening of every published envelope (addon 0.3.0).
# The Lean core proves containment over Rat; float endpoints can round
# inward by ~1e-15 (measured max deviation vs exact arithmetic, see
# files/differential-rounding-2026-12-29.md). Widening outward by 1e-9
# restores a containment margin at negligible width cost (max +2e-9).
ENVELOPE_EPSILON = 1e-9


def widen_outward(
    interval: tuple[float, float], epsilon: float = ENVELOPE_EPSILON
) -> tuple[float, float]:
    lo, hi = interval
    return (max(0.0, lo - epsilon), min(1.0, hi + epsilon))


def canonical_payload_json(payload: dict) -> str:
    """Serialize a belief-update payload to its canonical JSON string.

    This exact string is what crosses to the Node shim (as ``payload_json``)
    and what gets signed downstream. Signing a re-serialized parse of the
    payload would break across Python/Node number formatting differences
    (``1.0`` vs ``1``, exponent notation), so the string generated here is
    the signed artifact, byte for byte.
    """
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def sensor_no_from_entity_id(entity_id: str) -> int | None:
    if entity_id.startswith(ENTITY_PREFIX):
        suffix = entity_id[len(ENTITY_PREFIX):]
        if suffix.isdigit():
            return int(suffix)
    return None


def entity_id_for_sensor(sensor_no: int) -> str:
    return f"{ENTITY_PREFIX}{sensor_no}"


@dataclass
class _EpisodeTracker:
    kind: str
    start: datetime | None = None
    last: datetime | None = None
    minutes: int = 0
    peak_ghost_L: float = 0.0

    def observe(self, active: bool, t: datetime, ghost_L: float) -> tuple | None:
        """Feed one tick. Returns (start, last, minutes, peak) on completion."""
        if active:
            if self.start is None:
                self.start = t
                self.minutes = 0
                self.peak_ghost_L = 0.0
            self.last = t
            self.minutes += 1
            self.peak_ghost_L = max(self.peak_ghost_L, ghost_L)
            return None
        return self.close()

    def close(self) -> tuple | None:
        if self.start is None:
            return None
        done = (self.start, self.last, self.minutes, self.peak_ghost_L)
        self.start = None
        self.last = None
        self.minutes = 0
        self.peak_ghost_L = 0.0
        return done


@dataclass
class _ZoneState:
    name: str
    target_sensor: int
    filters: dict[str, ScenarioFilter]
    uncorroborated_minutes: int = 0
    started: bool = False  # first tick consumed (filter `first=True`)
    first_tick_utc: datetime | None = None
    last_support_activity_utc: datetime | None = None
    episodes: dict[str, _EpisodeTracker] = field(
        default_factory=lambda: {
            kind: _EpisodeTracker(kind)
            for kind in ("suspect", "abstain_long", "unavailable")
        }
    )


class BeliefEngine:
    def __init__(self, db: BeliefDB, config: dict | None = None):
        self.db = db
        self.config = config if config is not None else load_config()
        self.model_version = self.config["model_version"]
        self.support_sensors = list(self.config["support_sensors"])
        self.mechanics_sensor = int(self.config["mechanics_sensor"])
        self.whole_room_sensor = int(self.config["whole_room_sensor"])
        # Timelines for every FP2 sensor we may hear about (1..11 per
        # design section 4 Phase 3a); unknown sensors get one on demand.
        self._events: dict[int, list[Event]] = {n: [] for n in range(1, 12)}
        self.zones: dict[str, _ZoneState] = {}
        for zone_name, zone_cfg in self.config["zones"].items():
            self.zones[zone_name] = _ZoneState(
                name=zone_name,
                target_sensor=int(zone_cfg["presence_sensor"]),
                filters={
                    name: ScenarioFilter(config=self.config, scenario_name=name)
                    for name in self.config["scenarios"]
                },
            )
        self.last_event_utc: datetime | None = None
        # seq continues across restarts: one health row per recorded tick.
        self.seq = db.table_count("health")
        self.last_observations: dict[str, Observation] = {}

    # -- ingestion ---------------------------------------------------------
    def _fold_event(self, sensor_no: int, event: Event) -> None:
        events = self._events.setdefault(sensor_no, [])
        times = [e.t for e in events]
        i = bisect.bisect_left(times, event.t)
        if i < len(events) and events[i].t == event.t:
            events[i] = event  # duplicate timestamp: last row wins (phase1a)
        else:
            events.insert(i, event)

    def timeline(self, sensor_no: int) -> Timeline:
        return Timeline(list(self._events.get(sensor_no, [])))

    def ingest_observation(
        self,
        entity_id: str,
        state: str,
        received_utc: str | datetime,
        source: str = "subscribe",
        last_changed: str | datetime | None = None,
        last_updated: str | datetime | None = None,
        last_reported: str | datetime | None = None,
        attributes: dict | None = None,
        context_id: str | None = None,
        record_db: bool = True,
    ) -> int | None:
        """Append one observation event and fold it into the timelines.

        Effective time for the timeline is ``last_changed`` when present,
        else ``received_utc``. Returns the observation row id, or None when
        ``record_db`` is False (restart read-back of rows already stored).
        Non-FP2 entities are stored but have no timeline in Phase 3a.
        """
        received = parse_utc(received_utc)
        obs_id = None
        if record_db:
            obs_id = self.db.insert_observation(
                entity_id=entity_id,
                state=state,
                received_utc=received,
                source=source,
                last_changed_utc=last_changed,
                last_updated_utc=last_updated,
                last_reported_utc=last_reported,
                attributes=attributes,
                context_id=context_id,
            )
        sensor_no = sensor_no_from_entity_id(entity_id)
        if sensor_no is not None:
            effective = parse_utc(last_changed) if last_changed else received
            self._fold_event(sensor_no, Event(t=effective, state=state))
        if self.last_event_utc is None or received > self.last_event_utc:
            self.last_event_utc = received
        return obs_id

    def ingest_history(
        self,
        entity_id: str,
        points: list[dict],
        received_utc: str | datetime,
        source: str = "history",
    ) -> int:
        """Fold backfill/history points in. Idempotent at the DB level:
        a point already stored as (entity, last_changed, state) is not
        appended again. Returns the number of newly appended rows."""
        received = parse_utc(received_utc)
        appended = 0
        for point in points:
            t = parse_utc(point["t"])
            state = str(point["state"])
            if not self.db.observation_exists(entity_id, t, state):
                self.db.insert_observation(
                    entity_id=entity_id,
                    state=state,
                    received_utc=received,
                    source=source,
                    last_changed_utc=t,
                )
                appended += 1
            sensor_no = sensor_no_from_entity_id(entity_id)
            if sensor_no is not None:
                self._fold_event(sensor_no, Event(t=t, state=state))
        if self.last_event_utc is None or received > self.last_event_utc:
            self.last_event_utc = received
        return appended

    def load_readback(self, rows: list[dict]) -> None:
        """Fold stored observation rows back into the timelines (no DB writes)."""
        for row in rows:
            self.ingest_observation(
                entity_id=row["entity_id"],
                state=row["state"],
                received_utc=row["received_utc"],
                source=row["source"],
                last_changed=row["last_changed_utc"],
                last_updated=row["last_updated_utc"],
                last_reported=row["last_reported_utc"],
                context_id=row["context_id"],
                record_db=False,
            )

    def record_gap(
        self,
        start_utc: str | datetime,
        end_utc: str | datetime,
        reason: str,
        entity_id: str | None = None,
        recovered: bool = False,
    ) -> int:
        return self.db.insert_gap(
            start_utc, end_utc, reason, entity_id=entity_id, recovered=recovered
        )

    # -- observation construction (== phase1a build_observations) ----------
    def _build_observation(
        self, zone: _ZoneState, t: datetime, subscription_state: str
    ) -> Observation:
        timelines = {
            n: Timeline(self._events.get(n, []))
            for n in (
                [zone.target_sensor, self.mechanics_sensor, self.whole_room_sensor]
                + self.support_sensors
            )
        }
        target = timelines[zone.target_sensor]
        prev = t - timedelta(seconds=60)
        target_state = target.state_at(t)
        if subscription_state != "connected":
            # Stale carry-forward during a disconnect is unknown, not off.
            target_state = "unknown"
        support_activity = any(
            timelines[s].was_on_in(prev, t) for s in self.support_sensors
        )
        support_known = any(
            timelines[s].state_at(t) in ("on", "off")
            for s in self.support_sensors
        )
        if target_state == "on" and not support_activity:
            zone.uncorroborated_minutes += 1
        else:
            zone.uncorroborated_minutes = 0
        if support_activity:
            zone.last_support_activity_utc = t
        on_since = target.on_since(t)
        continuous = (
            (t - on_since).total_seconds() / 60.0 if on_since is not None else 0.0
        )
        return Observation(
            t=t,
            target_state=target_state,
            support_activity=support_activity,
            support_known=support_known,
            mechanics_state=timelines[self.mechanics_sensor].state_at(t),
            whole_room_state=timelines[self.whole_room_sensor].state_at(t),
            target_transitions=target.transitions_in(prev, t),
            continuous_on_minutes=continuous,
            uncorroborated_minutes=zone.uncorroborated_minutes,
        )

    # -- use-case recommendations -------------------------------------------
    def _recommendations(
        self,
        zone: _ZoneState,
        obs: Observation,
        decision: str,
        reason: str,
        room: tuple[float, float],
        target_interval: tuple[float, float],
        ghost: tuple[float, float],
        t: datetime,
    ) -> list[tuple[str, str, dict]]:
        th = self.config["thresholds"]
        crosses = (
            target_interval[0] < th["present_target_lower"]
            and room[1] > th["absent_room_upper"]
        )
        out: list[tuple[str, str, dict]] = []

        # notify: suspect condition unchanged; abstain alone never notifies.
        # The 20-min variant is recorded in parallel for later comparison.
        would_suspect_20 = bool(
            obs.target_state == "on"
            and obs.uncorroborated_minutes
            >= NOTIFY_PARALLEL_UNCORROBORATED_MINUTES
            and ghost[0] < th["suspect_ghost_lower"]
            and crosses
            and decision != "present"
        )
        out.append((
            "notify",
            "notify" if decision == "suspect" else "no_notify",
            {
                "suspect_ghost_lower": th["suspect_ghost_lower"],
                "suspect_uncorroborated_minutes":
                    th["suspect_uncorroborated_minutes"],
                "abstain_alone_notify": False,
                "parallel_20min_would_suspect": would_suspect_20,
                "decision": decision,
            },
        ))

        # light_hold: hold the absent-light-off while abstain, capped at
        # 30 min after support activity stops; absent releases immediately.
        reference = zone.last_support_activity_utc or zone.first_tick_utc or t
        minutes_since_support = max(
            0.0, (t - reference).total_seconds() / 60.0
        )
        if decision == "absent":
            light = "allow_off"
        elif decision == "abstain" and (
            minutes_since_support > LIGHT_HOLD_CAP_MINUTES
        ):
            light = "release_hold"
        else:  # present / suspect / abstain within cap: fail-safe hold
            light = "hold"
        out.append((
            "light_hold",
            light,
            {
                "hold_cap_minutes_after_support_stop": LIGHT_HOLD_CAP_MINUTES,
                "minutes_since_support_activity": round(minutes_since_support, 3),
                "absent_room_upper": th["absent_room_upper"],
                "decision": decision,
            },
        ))

        # vacuum_gate: strictest; abstain (incl. unavailable) never starts.
        out.append((
            "vacuum_gate",
            "allow_start" if decision == "absent" else "do_not_start",
            {
                "absent_room_upper": th["absent_room_upper"],
                "abstain_starts": False,
                "decision": decision,
            },
        ))

        # ai_context: hand over the interval + reason, never binarized;
        # in particular an abstain/E-class minute is not "absent".
        out.append((
            "ai_context",
            decision,
            {
                "interval_kind": "scenario_envelope",
                "room": [room[0], room[1]],
                "ghost": [ghost[0], ghost[1]],
                "reason": reason,
                "target_state": obs.target_state,
                "support_activity": obs.support_activity,
                "uncorroborated_minutes": obs.uncorroborated_minutes,
            },
        ))
        return out

    # -- tick ----------------------------------------------------------------
    def tick(
        self,
        tick_utc: str | datetime,
        subscription_state: str = "connected",
        record: bool = True,
        liveness_age_sec: float | None = None,
    ) -> dict | None:
        """Advance every zone one minute. Returns the belief-update payload,
        or None for a warm-up (record=False) tick.

        ``liveness_age_sec`` is the age of the last observation-path
        liveness confirmation (shim status/heartbeat/observation receipt;
        see guard.py). None means never confirmed and is stale: decisive
        decisions downgrade to abstain. Warm-up replay passes 0.0 because
        replayed minutes are historical, not live claims."""
        t = parse_utc(tick_utc)
        watermark = self.db.max_observation_id()
        zones_payload: dict[str, dict] = {}
        guard_fired: list[str] = []

        for zone in self.zones.values():
            if zone.first_tick_utc is None:
                zone.first_tick_utc = t
            obs = self._build_observation(zone, t, subscription_state)
            self.last_observations[zone.name] = obs
            for flt in zone.filters.values():
                flt.step(obs, first=not zone.started)
            zone.started = True

            target_i = _envelope([f.p_target() for f in zone.filters.values()])
            room_i = _envelope([f.p_room() for f in zone.filters.values()])
            ghost_i = _envelope([f.p_ghost() for f in zone.filters.values()])
            mis_i = _envelope(
                [f.p_misattribution() for f in zone.filters.values()]
            )
            fault_env = {
                fault: _envelope(
                    [f.fault_distribution()[fault] for f in zone.filters.values()]
                )
                for fault in FAULTS
            }
            if obs.target_state in ("unavailable", "unknown"):
                run = max(f.unavailable_run for f in zone.filters.values())
                w = min(
                    self.config["unavailable_widening_cap"],
                    self.config["unavailable_widening_per_min"] * run,
                )
                target_i = _widen(target_i, w)
                room_i = _widen(room_i, w)
                ghost_i = _widen(ghost_i, w)
                mis_i = _widen(mis_i, w)
            # Epsilon outward widening before deciding, so the recorded
            # intervals, the payload and the decision all see the same
            # containment-margined envelope.
            target_i = widen_outward(target_i)
            room_i = widen_outward(room_i)
            ghost_i = widen_outward(ghost_i)
            mis_i = widen_outward(mis_i)
            fault_env = {
                fault: widen_outward(env) for fault, env in fault_env.items()
            }
            decision, reason = decide(
                obs, target_i, room_i, ghost_i, self.config["thresholds"]
            )
            # Downgrade-only guards (freshness + asymmetric absent),
            # applied before episode tracking and recommendations so the
            # recorded decision is the guarded one (auditability).
            guarded_decision, guarded_reason = apply_guards(
                decision,
                reason,
                GuardInputs(
                    support_activity=obs.support_activity,
                    support_known=obs.support_known,
                    subscription_state=subscription_state,
                    liveness_age_sec=liveness_age_sec,
                ),
            )
            if guarded_decision != decision:
                guard_fired.append(
                    f"{zone.name}:"
                    + ("freshness" if "freshness guard" in guarded_reason
                       else "asymmetric")
                )
            decision, reason = guarded_decision, guarded_reason
            if subscription_state != "connected":
                reason = f"{reason} (subscription {subscription_state})"

            self._track_episodes(zone, obs, decision, ghost_i[0], t, record)

            if record:
                belief_id = self.db.insert_belief(
                    tick_utc=t,
                    target=zone.name,
                    room=room_i,
                    target_interval=target_i,
                    ghost=ghost_i,
                    misattribution=mis_i,
                    fault_probs=fault_env,
                    decision=decision,
                    reason=reason,
                    model_version=self.model_version,
                    input_watermark=watermark,
                )
                for use_case, recommendation, thresholds in self._recommendations(
                    zone, obs, decision, reason, room_i, target_i, ghost_i, t
                ):
                    self.db.insert_decision(
                        tick_utc=t,
                        use_case=use_case,
                        recommendation=recommendation,
                        thresholds=thresholds,
                        belief_id=belief_id,
                    )

            zones_payload[zone.name] = {
                "room": [room_i[0], room_i[1]],
                "target": [target_i[0], target_i[1]],
                "ghost": [ghost_i[0], ghost_i[1]],
                "misattribution": [mis_i[0], mis_i[1]],
                "decision": decision,
                "suspect": decision == "suspect",
                "reason": reason,
                "fault_probs": {
                    fault: [lo, hi] for fault, (lo, hi) in fault_env.items()
                },
            }

        if not record:
            return None
        self.seq += 1
        self.db.insert_health(
            tick_utc=t,
            subscription_state=subscription_state,
            model_version=self.model_version,
            addon_version=ADDON_VERSION,
            last_event_utc=self.last_event_utc,
        )
        return {
            "version": 1,
            "seq": self.seq,
            "tick_utc": fmt_utc(t),
            "model_version": self.model_version,
            "addon_version": ADDON_VERSION,
            "health": {
                "subscription_state": subscription_state,
                "last_event_utc": fmt_utc(self.last_event_utc),
                # Guard observability (design doc section 4.4). Extra
                # health keys are ignored by the current companion.
                "liveness_age_sec": (
                    None
                    if liveness_age_sec is None
                    else round(liveness_age_sec, 1)
                ),
                "guard_fired": guard_fired,
            },
            "zones": zones_payload,
        }

    def _track_episodes(
        self,
        zone: _ZoneState,
        obs: Observation,
        decision: str,
        ghost_L: float,
        t: datetime,
        record: bool,
    ) -> None:
        active = {
            "suspect": decision == "suspect",
            "abstain_long": decision == "abstain"
            and obs.target_state in ("on", "off"),
            "unavailable": obs.target_state in ("unavailable", "unknown"),
        }
        for kind, tracker in zone.episodes.items():
            done = tracker.observe(active[kind], t, ghost_L)
            if done is None or not record:
                continue
            start, last, minutes, peak = done
            if kind == "abstain_long" and minutes < ABSTAIN_LONG_MINUTES:
                continue
            self.db.insert_episode(
                kind=kind,
                target=zone.name,
                start_utc=start,
                end_utc=last,
                peak_ghost_L=peak,
            )

    def close_open_episodes(self, end_utc: str | datetime) -> int:
        """Flush still-open episodes at clean shutdown. Returns rows written.
        ``end_utc`` is accepted for symmetry; the stored end is the last tick
        actually observed in the episode, not the shutdown time."""
        written = 0
        for zone in self.zones.values():
            for kind, tracker in zone.episodes.items():
                done = tracker.close()
                if done is None:
                    continue
                start, last, minutes, peak = done
                if kind == "abstain_long" and minutes < ABSTAIN_LONG_MINUTES:
                    continue
                self.db.insert_episode(
                    kind=kind,
                    target=zone.name,
                    start_utc=start,
                    end_utc=last,
                    peak_ghost_L=peak,
                )
                written += 1
        return written

    def replay(
        self,
        start_utc: str | datetime,
        end_utc: str | datetime,
        subscription_state: str = "connected",
    ) -> int:
        """Warm the filters over [start, end] minute ticks without recording.
        Returns the number of ticks replayed."""
        t = parse_utc(start_utc)
        end = parse_utc(end_utc)
        ticks = 0
        while t <= end:
            self.tick(
                t,
                subscription_state=subscription_state,
                record=False,
                liveness_age_sec=0.0,
            )
            ticks += 1
            t += timedelta(minutes=1)
        return ticks


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
