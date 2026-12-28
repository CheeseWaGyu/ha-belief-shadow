#!/usr/bin/env python3
# Copied verbatim from phase1a/phantom_phase1a.py for Phase 3 shadow mode
# (2026-12-28); the only change is this comment. model_version stays
# "phase1a-v2" (see config.json beside this file, also copied verbatim).
"""Phase 1a offline prototype: fault-mode HMM with scenario-envelope belief intervals.

Design: ~/workspace/goals/phantom-probability/files/design-philosophy-2026-12-27.md
        ~/workspace/goals/phantom-probability/files/phase1-offline-prototype.md

Properties by construction:
- Filtering only. The belief at minute t depends on observations at minutes <= t.
- unavailable/unknown target observations are neutral evidence about occupancy
  (emission factor independent of occupancy; occupancy transition frozen),
  widen the output interval, and force an `abstain` decision. They are never
  converted to `off`.
- Output intervals are the envelope (min/max) over named parameter scenarios.
  This is a scenario envelope, NOT a proven credal lower/upper bound.
- Standard library only. Deterministic: same input + same config -> same output.
"""

from __future__ import annotations

import bisect
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
OCCUPANCY = ("absent", "target", "elsewhere", "bed")
FAULTS = ("normal", "ghost", "stuck_off", "flicker", "unavailable")
ENTITY_PREFIX = "binary_sensor.bedroom_presence_sensor_fp2_f9cb_presence_sensor_"


def load_config(path: Path | None = None) -> dict:
    if path is None:
        path = Path(__file__).with_name("config.json")
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# Input normalization
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    t: datetime  # timezone-aware
    state: str  # on / off / unavailable / unknown (anything else kept verbatim)


def normalize_history(raw: dict) -> dict[int, list[Event]]:
    """Varco history JSON {entity_id: [{state, t, v}]} -> {sensor_no: [Event]}.

    States other than on/off/unavailable are preserved as-is and treated as
    unknown downstream; they are never coerced to off.
    """
    out: dict[int, list[Event]] = {}
    for entity_id, rows in raw.items():
        if not entity_id.startswith(ENTITY_PREFIX):
            continue
        sensor = int(entity_id[len(ENTITY_PREFIX):])
        events: list[Event] = []
        for row in rows:
            t = datetime.fromisoformat(row["t"])
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            events.append(Event(t=t, state=str(row["state"])))
        events.sort(key=lambda e: e.t)
        # Collapse duplicate timestamps, keeping the last row.
        deduped: list[Event] = []
        for e in events:
            if deduped and deduped[-1].t == e.t:
                deduped[-1] = e
            else:
                deduped.append(e)
        out[sensor] = deduped
    return out


class Timeline:
    """Carry-forward state lookup over one sensor's event list."""

    def __init__(self, events: list[Event]):
        self.events = events
        self.times = [e.t for e in events]

    def state_at(self, t: datetime) -> str:
        i = bisect.bisect_right(self.times, t) - 1
        if i < 0:
            return "unknown"
        return self.events[i].state

    def transitions_in(self, start: datetime, end: datetime) -> int:
        lo = bisect.bisect_right(self.times, start)
        hi = bisect.bisect_right(self.times, end)
        return hi - lo

    def was_on_in(self, start: datetime, end: datetime) -> bool:
        """True if state was `on` at any instant in (start, end]."""
        if self.state_at(start) == "on":
            return True
        lo = bisect.bisect_right(self.times, start)
        hi = bisect.bisect_right(self.times, end)
        return any(self.events[i].state == "on" for i in range(lo, hi))

    def on_since(self, t: datetime) -> datetime | None:
        """Start of the current continuous `on` run at t, or None if not on."""
        i = bisect.bisect_right(self.times, t) - 1
        if i < 0 or self.events[i].state != "on":
            return None
        while i > 0 and self.events[i - 1].state == "on":
            i -= 1
        return self.events[i].t


@dataclass
class Observation:
    t: datetime  # minute timestamp (JST), observation window is (t-60s, t]
    target_state: str  # on / off / unavailable / unknown
    support_activity: bool  # any support zone on during the minute
    support_known: bool  # at least one support zone not unavailable/unknown
    mechanics_state: str
    whole_room_state: str
    target_transitions: int  # target transitions in the minute
    continuous_on_minutes: float  # causal: duration of current ON run at t
    uncorroborated_minutes: int  # causal run of sampled minutes target-on, no support


def build_observations(
    timelines: dict[int, Timeline],
    target_sensor: int,
    support_sensors: list[int],
    mechanics_sensor: int,
    whole_room_sensor: int,
    start: datetime,
    end: datetime,
) -> list[Observation]:
    """1-minute observations from `start` to `end` inclusive. Causal only."""
    target = timelines[target_sensor]
    obs: list[Observation] = []
    uncorroborated = 0
    t = start
    while t <= end:
        prev = t - timedelta(seconds=60)
        target_state = target.state_at(t)
        support_activity = any(
            timelines[s].was_on_in(prev, t) for s in support_sensors
        )
        support_known = any(
            timelines[s].state_at(t) in ("on", "off") for s in support_sensors
        )
        if target_state == "on" and not support_activity:
            uncorroborated += 1
        else:
            uncorroborated = 0
        on_since = target.on_since(t)
        continuous = (
            (t - on_since).total_seconds() / 60.0 if on_since is not None else 0.0
        )
        obs.append(
            Observation(
                t=t,
                target_state=target_state,
                support_activity=support_activity,
                support_known=support_known,
                mechanics_state=timelines[mechanics_sensor].state_at(t),
                whole_room_state=timelines[whole_room_sensor].state_at(t),
                target_transitions=target.transitions_in(prev, t),
                continuous_on_minutes=continuous,
                uncorroborated_minutes=uncorroborated,
            )
        )
        t += timedelta(minutes=1)
    return obs


# --------------------------------------------------------------------------
# HMM filter (one scenario)
# --------------------------------------------------------------------------

@dataclass
class ScenarioFilter:
    config: dict
    scenario_name: str
    belief: dict[tuple[str, str], float] = field(default_factory=dict)
    unavailable_run: int = 0
    prev_obs: Observation | None = None

    def __post_init__(self) -> None:
        if not self.belief:
            po = self.config["prior_occupancy"]
            pf = self.config["prior_fault"]
            self.belief = {
                (o, f): po[o] * pf[f] for o in OCCUPANCY for f in FAULTS
            }
            self._normalize()

    @property
    def params(self) -> dict:
        return self.config["scenarios"][self.scenario_name]

    def _normalize(self) -> None:
        total = sum(self.belief.values())
        if total <= 0:
            raise ValueError("belief collapsed to zero mass")
        for k in self.belief:
            self.belief[k] /= total

    def _fault_transition(self, obs: Observation) -> dict[str, dict[str, float]]:
        p = self.params
        # Semi-Markov flavour: ghost exit hazard grows with observed ON duration.
        duration_factor = 1.0
        if obs.continuous_on_minutes >= 90:
            duration_factor = 1.8
        elif obs.continuous_on_minutes < 30:
            duration_factor = 0.7
        ghost_exit = min(0.9, p["ghost_exit_per_min"] * duration_factor)
        exits = {
            "ghost": ghost_exit,
            "stuck_off": 0.02,
            "flicker": 0.2,
            "unavailable": 0.05,
        }
        entries = {
            "ghost": p["ghost_entry_per_min"],
            "stuck_off": p["stuck_off_entry_per_min"],
            "flicker": p["flicker_entry_per_min"],
            "unavailable": p["unavailable_entry_per_min"],
        }
        trans: dict[str, dict[str, float]] = {}
        # From normal: enter a fault mode with small probability.
        row = {"normal": 1.0 - sum(entries.values())}
        row.update(entries)
        trans["normal"] = row
        # From a fault mode: exit to normal, otherwise persist.
        for f, exit_p in exits.items():
            trans[f] = {"normal": exit_p, f: 1.0 - exit_p}
        return trans

    def _emission(self, obs: Observation, occupancy: str, fault: str) -> float:
        p = self.params
        fe = self.config["fault_emission"]
        if obs.target_state in ("unavailable", "unknown"):
            # Neutral about occupancy: factor depends only on fault mode.
            if fault == "unavailable":
                return fe["target_unavailable_given_unavailable"]
            return fe["target_unavailable_given_other"]
        # Target known on/off. Markov emission: evidence comes from onset /
        # persistence / offset rates, not from re-counting the same persistent
        # level as independent evidence every minute (v1 flaw, see config note).
        if fault == "unavailable":
            like = fe["target_known_given_unavailable"]
        else:
            prev = self.prev_obs
            if prev is None or prev.target_state not in ("on", "off"):
                # First minute / recovery from unavailable: level emission.
                if fault == "normal":
                    p_on = p["target_on_normal"][occupancy]
                elif fault == "ghost":
                    p_on = fe["target_on_given_ghost"]
                elif fault == "stuck_off":
                    p_on = fe["target_on_given_stuck_off"]
                else:  # flicker
                    p_on = fe["target_on_given_flicker"]
                like = p_on if obs.target_state == "on" else 1.0 - p_on
            else:
                if fault == "normal":
                    onset = p["target_onset_normal"][occupancy]
                    persist = p["target_persist_normal"][occupancy]
                elif fault == "ghost":
                    onset = fe["target_onset_given_ghost"]
                    persist = fe["target_persist_given_ghost"]
                elif fault == "stuck_off":
                    onset = fe["target_onset_given_stuck_off"]
                    persist = fe["target_persist_given_stuck_off"]
                else:  # flicker
                    onset = fe["target_onset_given_flicker"]
                    persist = fe["target_persist_given_flicker"]
                if prev.target_state == "on":
                    p_on = persist
                else:
                    p_on = onset
                like = p_on if obs.target_state == "on" else 1.0 - p_on
        # Support activity summary (not per-zone independent product), also
        # Markov: onset/persistence rather than level re-counting.
        if obs.support_known and fault != "unavailable":
            prev = self.prev_obs
            if prev is None or not prev.support_known:
                p_sup = p["support_activity"][occupancy]
            elif prev.support_activity:
                p_sup = p["support_persist"][occupancy]
            else:
                p_sup = p["support_onset"][occupancy]
            like *= p_sup if obs.support_activity else 1.0 - p_sup
        # Transition-count feature (flicker signature).
        cat = 0 if obs.target_transitions == 0 else (1 if obs.target_transitions == 1 else 2)
        table = self.config["transition_count_emission"]
        like *= table["flicker"][cat] if fault == "flicker" else table["other"][cat]
        return max(like, 1e-12)

    def step(self, obs: Observation, first: bool = False) -> None:
        unavailable = obs.target_state in ("unavailable", "unknown")
        if unavailable:
            self.unavailable_run += 1
        else:
            self.unavailable_run = 0
        if not first:
            fault_trans = self._fault_transition(obs)
            occ_trans = self.config["occupancy_transition"]
            new: dict[tuple[str, str], float] = {
                (o, f): 0.0 for o in OCCUPANCY for f in FAULTS
            }
            for (o, f), mass in self.belief.items():
                if mass == 0.0:
                    continue
                if unavailable:
                    # Freeze occupancy (unavailable is not absence evidence);
                    # fault mass moves toward `unavailable`.
                    if f == "unavailable":
                        new[(o, f)] += mass * 0.98
                        new[(o, "normal")] += mass * 0.02
                    else:
                        new[(o, "unavailable")] += mass * 0.9
                        new[(o, f)] += mass * 0.1
                else:
                    for o2, po in occ_trans[o].items():
                        for f2, pf in fault_trans[f].items():
                            new[(o2, f2)] += mass * po * pf
            self.belief = new
        for key in self.belief:
            self.belief[key] *= self._emission(obs, key[0], key[1])
        self._normalize()
        self.prev_obs = obs

    # Marginals -------------------------------------------------------------
    def p_target(self) -> float:
        return sum(m for (o, _), m in self.belief.items() if o == "target")

    def p_room(self) -> float:
        return sum(m for (o, _), m in self.belief.items() if o != "absent")

    def p_ghost(self) -> float:
        return sum(m for (_, f), m in self.belief.items() if f == "ghost")

    def p_misattribution(self) -> float:
        """Person elsewhere/bed while sensor behaves normally (zone misattribution)."""
        return sum(
            m
            for (o, f), m in self.belief.items()
            if o in ("elsewhere", "bed") and f == "normal"
        )

    def fault_distribution(self) -> dict[str, float]:
        return {
            f: sum(m for (_, ff), m in self.belief.items() if ff == f)
            for f in FAULTS
        }


# --------------------------------------------------------------------------
# Envelope + decision
# --------------------------------------------------------------------------

@dataclass
class MinuteResult:
    t: datetime
    zone: str
    obs: Observation
    target_interval: tuple[float, float]
    room_interval: tuple[float, float]
    ghost_interval: tuple[float, float]
    misattribution_interval: tuple[float, float]
    fault_envelope: dict[str, tuple[float, float]]
    decision: str  # present / absent / suspect / abstain
    reason: str


def decide(
    obs: Observation,
    target_interval: tuple[float, float],
    room_interval: tuple[float, float],
    ghost_interval: tuple[float, float],
    thresholds: dict,
) -> tuple[str, str]:
    if obs.target_state in ("unavailable", "unknown"):
        return "abstain", f"target {obs.target_state}; not absence evidence"
    if ghost_interval[0] >= thresholds["suspect_ghost_lower"]:
        return "suspect", f"ghost lower bound {ghost_interval[0]:.2f} >= {thresholds['suspect_ghost_lower']}"
    crosses = (
        target_interval[0] < thresholds["present_target_lower"]
        and room_interval[1] > thresholds["absent_room_upper"]
    )
    if (
        obs.target_state == "on"
        and obs.uncorroborated_minutes >= thresholds["suspect_uncorroborated_minutes"]
        and crosses
    ):
        return (
            "suspect",
            f"target on, uncorroborated {obs.uncorroborated_minutes} min, interval crosses thresholds",
        )
    if target_interval[0] >= thresholds["present_target_lower"]:
        return "present", f"target lower bound {target_interval[0]:.2f}"
    if room_interval[0] >= thresholds["present_room_lower"]:
        return "present", f"room lower bound {room_interval[0]:.2f} (zone position may be uncertain)"
    if room_interval[1] <= thresholds["absent_room_upper"]:
        return "absent", f"room upper bound {room_interval[1]:.2f}"
    return "abstain", "belief interval crosses decision thresholds"


def _envelope(values: list[float]) -> tuple[float, float]:
    lo, hi = min(values), max(values)
    # Clamp for numerical safety; construction already keeps values in [0, 1].
    return (max(0.0, min(1.0, lo)), max(0.0, min(1.0, hi)))


def _widen(interval: tuple[float, float], w: float) -> tuple[float, float]:
    lo, hi = interval
    return (max(0.0, lo * (1.0 - w)), min(1.0, hi + (1.0 - hi) * w))


def run_filter(
    observations: list[Observation], config: dict, zone: str
) -> list[MinuteResult]:
    filters = {
        name: ScenarioFilter(config=config, scenario_name=name)
        for name in config["scenarios"]
    }
    results: list[MinuteResult] = []
    for i, obs in enumerate(observations):
        for flt in filters.values():
            flt.step(obs, first=(i == 0))
        target_i = _envelope([f.p_target() for f in filters.values()])
        room_i = _envelope([f.p_room() for f in filters.values()])
        ghost_i = _envelope([f.p_ghost() for f in filters.values()])
        mis_i = _envelope([f.p_misattribution() for f in filters.values()])
        fault_env = {
            fault: _envelope(
                [f.fault_distribution()[fault] for f in filters.values()]
            )
            for fault in FAULTS
        }
        if obs.target_state in ("unavailable", "unknown"):
            run = max(f.unavailable_run for f in filters.values())
            w = min(
                config["unavailable_widening_cap"],
                config["unavailable_widening_per_min"] * run,
            )
            target_i = _widen(target_i, w)
            room_i = _widen(room_i, w)
            ghost_i = _widen(ghost_i, w)
            mis_i = _widen(mis_i, w)
        decision, reason = decide(
            obs, target_i, room_i, ghost_i, config["thresholds"]
        )
        results.append(
            MinuteResult(
                t=obs.t,
                zone=zone,
                obs=obs,
                target_interval=target_i,
                room_interval=room_i,
                ghost_interval=ghost_i,
                misattribution_interval=mis_i,
                fault_envelope=fault_env,
                decision=decision,
                reason=reason,
            )
        )
    return results
