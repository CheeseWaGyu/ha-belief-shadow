#!/usr/bin/env python3
"""Phase 1a backtest runner. Offline only: reads existing snapshots, writes
results under phase1a/results/. No HA connection of any kind."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from phantom_phase1a import (
    JST,
    MinuteResult,
    Observation,
    Timeline,
    build_observations,
    load_config,
    normalize_history,
    run_filter,
)

BASE = Path(__file__).resolve().parent
GOAL = BASE.parent
SNAPSHOTS = [
    GOAL / "hidden_files" / "history-check-20261227-balcony-window-whole.json",
    GOAL / "hidden_files" / "history-check-20261227-other-zones.json",
]
RESULTS = BASE / "results"


def jst(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=JST)


def fmt(t: datetime | None) -> str | None:
    return t.strftime("%Y-%m-%d %H:%M:%S JST") if t else None


def decision_counts(results: list[MinuteResult], start: datetime, end: datetime) -> dict:
    c = Counter(r.decision for r in results if start <= r.t <= end)
    total = sum(c.values())
    return {"minutes": total, "counts": dict(c),
            "fractions": {k: round(v / total, 4) if total else 0 for k, v in c.items()}}


def first_decision(results, decisions, start, end):
    for r in results:
        if start <= r.t <= end and r.decision in decisions:
            return r
    return None


def episodes(results, decision, start, end, merge_gap_min=10):
    eps = []
    cur = None
    for r in results:
        if not (start <= r.t <= end):
            continue
        if r.decision == decision:
            if cur and (r.t - cur["end"]).total_seconds() <= (merge_gap_min + 1) * 60:
                cur["end"] = r.t
                cur["minutes"] += 1
            else:
                if cur:
                    eps.append(cur)
                cur = {"start": r.t, "end": r.t, "minutes": 1}
    if cur:
        eps.append(cur)
    return [
        {"start": fmt(e["start"]), "end": fmt(e["end"]), "suspect_minutes": e["minutes"]}
        for e in eps
    ]


def snapshot_at(results, t):
    for r in results:
        if r.t >= t:
            return {
                "t": fmt(r.t), "decision": r.decision, "reason": r.reason,
                "target_state": r.obs.target_state,
                "uncorroborated_minutes": r.obs.uncorroborated_minutes,
                "target_interval": [round(x, 3) for x in r.target_interval],
                "room_interval": [round(x, 3) for x in r.room_interval],
                "ghost_interval": [round(x, 3) for x in r.ghost_interval],
                "misattribution_interval": [round(x, 3) for x in r.misattribution_interval],
            }
    return None


def write_csv(results: list[MinuteResult], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([
            "t_jst", "zone", "target_state", "support_activity", "mechanics_state",
            "whole_room_state", "target_transitions", "continuous_on_minutes",
            "uncorroborated_minutes", "target_L", "target_U", "room_L", "room_U",
            "ghost_L", "ghost_U", "misattribution_L", "misattribution_U",
            "decision", "reason",
        ])
        for r in results:
            w.writerow([
                r.t.strftime("%Y-%m-%d %H:%M:%S"), r.zone, r.obs.target_state,
                int(r.obs.support_activity), r.obs.mechanics_state,
                r.obs.whole_room_state, r.obs.target_transitions,
                round(r.obs.continuous_on_minutes, 1), r.obs.uncorroborated_minutes,
                *[round(x, 4) for x in r.target_interval],
                *[round(x, 4) for x in r.room_interval],
                *[round(x, 4) for x in r.ghost_interval],
                *[round(x, 4) for x in r.misattribution_interval],
                r.decision, r.reason,
            ])


def synthetic_20261212(config) -> list[MinuteResult]:
    """Reconstructed 2026-12-12 Balcony ghost trace (NOT recorded history).

    From phase1-offline-prototype.md section 2.3: Balcony ON 19:35:57-21:20:04,
    Desk/Desk Chair activity until ~19:50, uncorroborated 19:50:39-20:22:59 and
    20:27:49-21:01:38, brief visits ~20:23, 21:01, 21:17. Support activity
    between the documented points is approximated; unknown detail is not
    invented beyond these intervals.
    """
    obs: list[Observation] = []
    uncorroborated = 0
    t = jst("2026-12-12 19:00:00")
    end = jst("2026-12-12 21:30:00")
    while t <= end:
        target_on = jst("2026-12-12 19:36:00") <= t <= jst("2026-12-12 21:20:00")
        support = (
            t <= jst("2026-12-12 19:50:00")
            or jst("2026-12-12 20:23:00") <= t <= jst("2026-12-12 20:27:00")
            or jst("2026-12-12 21:02:00") <= t <= jst("2026-12-12 21:03:00")
            or jst("2026-12-12 21:17:00") <= t <= jst("2026-12-12 21:18:00")
        )
        if target_on and not support:
            uncorroborated += 1
        else:
            uncorroborated = 0
        continuous = (
            (t - jst("2026-12-12 19:35:57")).total_seconds() / 60.0 if target_on else 0.0
        )
        obs.append(Observation(
            t=t,
            target_state="on" if target_on else "off",
            support_activity=support,
            support_known=True,
            mechanics_state="off",
            whole_room_state="on" if (target_on or support) else "off",
            target_transitions=1 if t in (jst("2026-12-12 19:36:00"), jst("2026-12-12 21:21:00")) else 0,
            continuous_on_minutes=continuous,
            uncorroborated_minutes=uncorroborated,
        ))
        t += timedelta(minutes=1)
    return run_filter(obs, config, "balcony-reconstructed-20261212")


def main() -> None:
    config = load_config()
    RESULTS.mkdir(exist_ok=True)
    raw: dict = {}
    hashes = {}
    for p in SNAPSHOTS:
        data = p.read_bytes()
        hashes[p.name] = hashlib.sha256(data).hexdigest()
        raw.update(json.loads(data))
    timelines = {s: Timeline(ev) for s, ev in normalize_history(raw).items()}

    start, end = jst("2026-12-17 15:00:00"), jst("2026-12-27 10:00:00")
    all_results: dict[str, list[MinuteResult]] = {}
    for zone, zcfg in config["zones"].items():
        obs = build_observations(
            timelines, zcfg["presence_sensor"], config["support_sensors"],
            config["mechanics_sensor"], config["whole_room_sensor"], start, end,
        )
        results = run_filter(obs, config, zone)
        all_results[zone] = results
        write_csv(results, RESULTS / f"minutes-{zone}.csv")

    balcony, window = all_results["balcony"], all_results["window"]
    summary: dict = {
        "model_version": config["model_version"],
        "input_sha256": hashes,
        "run_range_jst": [fmt(start), fmt(end)],
        "thresholds": config["thresholds"],
        "scenarios": list(config["scenarios"]),
    }

    # --- 2026-12-19 confirmed ghost (Balcony) ---
    ghost_on, ghost_off = jst("2026-12-19 20:04:22"), jst("2026-12-19 21:48:19")
    corroboration_loss = jst("2026-12-19 20:16:26")
    first_suspect = first_decision(balcony, {"suspect"}, ghost_on, ghost_off)
    first_abstain = first_decision(balcony, {"abstain", "suspect"}, corroboration_loss, ghost_off)
    summary["ghost_20261219_balcony"] = {
        "on_interval_jst": [fmt(ghost_on), fmt(ghost_off)],
        "corroboration_loss_jst": fmt(corroboration_loss),
        "first_suspect": fmt(first_suspect.t) if first_suspect else None,
        "first_suspect_reason": first_suspect.reason if first_suspect else None,
        "minutes_from_on_to_suspect": (
            round((first_suspect.t - ghost_on).total_seconds() / 60, 1) if first_suspect else None
        ),
        "minutes_from_corroboration_loss_to_suspect": (
            round((first_suspect.t - corroboration_loss).total_seconds() / 60, 1) if first_suspect else None
        ),
        "first_abstain_or_suspect_after_corroboration_loss": fmt(first_abstain.t) if first_abstain else None,
        "first_abstain_after_corroboration_loss": fmt(
            (first_decision(balcony, {"abstain"}, corroboration_loss, ghost_off) or first_abstain).t
        ) if first_abstain else None,
        "first_ghost_lower_ge_0.5": fmt(next(
            (r.t for r in balcony if ghost_on <= r.t <= ghost_off and r.ghost_interval[0] >= 0.5),
            None,
        )),
        "decisions_during_uncorroborated": decision_counts(
            balcony, corroboration_loss, jst("2026-12-19 21:37:00")),
        "existing_watch_reference": {
            "note": "muse_fp2_ghost_watch: 30/90 min continuous ON + support/PIR off + not sleeping. Phase 1a has no PIR/sleep input, so this is an FP2-only approximation.",
            "approx_30min_point_jst": "2026-12-19 20:34 JST (from memory notes)",
            "approx_90min_point_jst": "2026-12-19 21:34 JST (from memory notes)",
        },
        "trajectory": [
            snapshot_at(balcony, jst(f"2026-12-19 {hm}:00"))
            for hm in ("20:05", "20:16", "20:26", "20:36", "20:46", "21:00", "21:20", "21:37", "21:48")
        ],
        "control_same_evening_2230_36min_on_with_support": {
            "decisions": decision_counts(balcony, jst("2026-12-19 22:30:00"), jst("2026-12-19 23:06:00")),
            "at_2300": snapshot_at(balcony, jst("2026-12-19 23:00:00")),
        },
    }

    # --- Normal days 2026-12-20..26 ---
    nd_start, nd_end = jst("2026-12-20 00:00:00"), jst("2026-12-26 23:59:00")
    summary["normal_days_20261220_26"] = {}
    for zone, results in all_results.items():
        per_day = {}
        for d in range(20, 27):
            ds, de = jst(f"2026-12-{d} 00:00:00"), jst(f"2026-12-{d} 23:59:00")
            per_day[f"2026-12-{d}"] = decision_counts(results, ds, de)
        widths = [
            r.room_interval[1] - r.room_interval[0]
            for r in results if nd_start <= r.t <= nd_end
        ]
        summary["normal_days_20261220_26"][zone] = {
            "decisions": decision_counts(results, nd_start, nd_end),
            "suspect_episodes_merged_gap10min": episodes(results, "suspect", nd_start, nd_end),
            "per_day": per_day,
            "mean_room_interval_width": round(sum(widths) / len(widths), 3),
        }

    # --- 2026-12-18 all-zone unavailable ---
    unavail = {}
    for zone, results in all_results.items():
        window_res = [r for r in results
                      if jst("2026-12-18 21:00:00") <= r.t <= jst("2026-12-18 23:10:00")]
        unavail_minutes = [r for r in window_res if r.obs.target_state == "unavailable"]
        unavail[zone] = {
            "unavailable_minutes_sampled": len(unavail_minutes),
            "first_unavailable_minute": fmt(unavail_minutes[0].t) if unavail_minutes else None,
            "last_unavailable_minute": fmt(unavail_minutes[-1].t) if unavail_minutes else None,
            "decisions_while_unavailable": dict(Counter(r.decision for r in unavail_minutes)),
            "absent_while_unavailable": sum(1 for r in unavail_minutes if r.decision == "absent"),
            "room_interval_first": [round(x, 3) for x in unavail_minutes[0].room_interval] if unavail_minutes else None,
            "room_interval_last": [round(x, 3) for x in unavail_minutes[-1].room_interval] if unavail_minutes else None,
        }
    summary["unavailable_20261218_evening"] = unavail

    # --- Window long-ON unlabelled episodes (suspect check) ---
    summary["window_long_on_unlabelled"] = {}
    for label, a, b in [
        ("2026-12-21 05:15-05:49", "2026-12-21 05:15:00", "2026-12-21 05:49:00"),
        ("2026-12-24 05:20-05:56", "2026-12-24 05:20:00", "2026-12-24 05:56:00"),
        ("2026-12-27 01:53-02:53", "2026-12-27 01:53:00", "2026-12-27 02:53:00"),
    ]:
        fs = first_decision(window, {"suspect"}, jst(a), jst(b))
        summary["window_long_on_unlabelled"][label] = {
            "decisions": decision_counts(window, jst(a), jst(b)),
            "first_suspect": fmt(fs.t) if fs else None,
        }

    # --- 2026-12-12 reconstructed trace ---
    recon = synthetic_20261212(config)
    write_csv(recon, RESULTS / "minutes-balcony-reconstructed-20261212.csv")
    r_first_suspect = first_decision(recon, {"suspect"}, jst("2026-12-12 19:36:00"), jst("2026-12-12 21:20:00"))
    summary["reconstructed_20261212"] = {
        "note": "Synthetic reconstruction from documented intervals; not recorded history, not a statistical sample.",
        "first_suspect": fmt(r_first_suspect.t) if r_first_suspect else None,
        "first_suspect_reason": r_first_suspect.reason if r_first_suspect else None,
        "decisions_1950_2120": decision_counts(recon, jst("2026-12-12 19:50:00"), jst("2026-12-12 21:20:00")),
        "trajectory": [
            snapshot_at(recon, jst(f"2026-12-12 {hm}:00"))
            for hm in ("19:50", "20:10", "20:22", "20:40", "21:00", "21:20")
        ],
    }

    out = RESULTS / "backtest-summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
