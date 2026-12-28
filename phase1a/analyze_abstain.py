#!/usr/bin/env python3
"""Phase 1a abstain analysis (offline, existing results CSV only).

Reads results/minutes-{balcony,window}.csv produced by run_backtest.py and
classifies `abstain` minutes on normal days 2026-12-20..26 JST.
No Home Assistant access. Writes results/abstain-analysis.json and prints
a human-readable summary.

Usage:
    cd ~/workspace/goals/phantom-probability/phase1a
    python3 analyze_abstain.py
"""
from __future__ import annotations

import collections
import csv
import json
import statistics
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
NORMAL_START, NORMAL_END = date(2026, 12, 20), date(2026, 12, 26)
ZONES = ["balcony", "window"]


def load(zone: str) -> list[dict]:
    rows = list(csv.DictReader(open(RESULTS / f"minutes-{zone}.csv")))
    for r in rows:
        r["dt"] = datetime.fromisoformat(r["t_jst"])
        for k in ("support_activity", "target_transitions", "uncorroborated_minutes"):
            r[k] = int(float(r[k]))
        for k in ("continuous_on_minutes", "target_L", "target_U", "room_L",
                  "room_U", "ghost_L", "ghost_U", "misattribution_L",
                  "misattribution_U"):
            r[k] = float(r[k])
    run, prev, since_support = 0, None, 10**6
    for r in rows:
        run = run + 1 if r["target_state"] == prev else 1
        prev = r["target_state"]
        r["state_run"] = run  # minutes in current target_state (incl. this one)
        since_support = 0 if r["support_activity"] else since_support + 1
        r["since_support"] = since_support
    return rows


def counter(rows, key) -> dict:
    return {str(k): v for k, v in collections.Counter(key(r) for r in rows).most_common()}


def hour_band(h: int) -> str:
    return ("00-05" if h < 5 else "05-08" if h < 8 else "08-12" if h < 12
            else "12-17" if h < 17 else "17-22" if h < 22 else "22-24")


def run_bin(n: int) -> str:
    return ("1" if n == 1 else "2-3" if n <= 3 else "4-5" if n <= 5
            else "6-15" if n <= 15 else "16-30" if n <= 30
            else "31-60" if n <= 60 else "61+")


def since_bin(n: int) -> str:
    return ("0" if n == 0 else "1-5" if n <= 5 else "6-15" if n <= 15
            else "16-30" if n <= 30 else "31-60" if n <= 60 else "61+")


def width_bin(w: float) -> str:
    return ("<0.05" if w < 0.05 else "0.05-0.15" if w < 0.15
            else "0.15-0.30" if w < 0.30 else "0.30-0.50" if w < 0.50 else "0.50+")


def heuristic_class(r: dict) -> str:
    """Mutually exclusive proxy classes; NOT ground truth (see report)."""
    if r["target_state"] in ("unavailable", "unknown"):
        return "A_unavailable"
    if r["target_state"] == "on" and r["uncorroborated_minutes"] >= 10:
        return "B_target_on_uncorroborated>=10"
    if r["target_state"] == "on":
        return "C_target_on_corroborated_or_short"
    if r["support_activity"]:
        return "D_target_off_support_active"
    return "E_target_off_no_support"


def decide(r: dict, pl=0.8, au=0.2, gl=0.5, unc=30, pl_room=None) -> str:
    """Replicates phantom_phase1a.decide() on rounded CSV values.

    CSV intervals are rounded to 4 decimals, so recomputation can differ
    from the stored decision by ~1 minute per zone/week (observed: window 1).
    """
    if r["target_state"] in ("unavailable", "unknown"):
        return "abstain"
    if r["ghost_L"] >= gl:
        return "suspect"
    crosses = r["target_L"] < pl and r["room_U"] > au
    if r["target_state"] == "on" and r["uncorroborated_minutes"] >= unc and crosses:
        return "suspect"
    if r["target_L"] >= pl or r["room_L"] >= (pl if pl_room is None else pl_room):
        return "present"
    if r["room_U"] <= au:
        return "absent"
    return "abstain"


def episodes(rows: list[dict], norm: list[dict]) -> list[dict]:
    idx = {r["dt"]: i for i, r in enumerate(rows)}
    eps, cur = [], []
    for r in norm:
        if r["decision"] == "abstain":
            cur.append(r)
        elif cur:
            eps.append(cur)
            cur = []
    if cur:
        eps.append(cur)
    out = []
    for e in eps:
        i, j = idx[e[0]["dt"]], idx[e[-1]["dt"]]
        out.append({
            "start": str(e[0]["dt"]), "minutes": len(e),
            "before": rows[i - 1]["decision"] if i > 0 else "start",
            "after": rows[j + 1]["decision"] if j + 1 < len(rows) else "end",
            "support_minutes": sum(r["support_activity"] for r in e),
            "target_on_minutes": sum(r["target_state"] == "on" for r in e),
            "night_minutes": sum(r["dt"].hour >= 22 or r["dt"].hour < 5 for r in e),
        })
    return out


def analyze_zone(zone: str, rows: list[dict]) -> dict:
    norm = [r for r in rows if NORMAL_START <= r["dt"].date() <= NORMAL_END]
    ab = [r for r in norm if r["decision"] == "abstain"]
    idx = {r["dt"]: i for i, r in enumerate(rows)}

    def support_within(r, lo, hi):  # minutes offset range [lo, hi)
        i = idx[r["dt"]]
        return any(x["support_activity"] for x in rows[max(0, i + lo): i + hi])

    eps = episodes(rows, norm)
    ep_types = {}
    for e in eps:
        t = f"{e['before']}->{e['after']}"
        d = ep_types.setdefault(t, {"episodes": 0, "minutes": 0, "durations": [],
                                    "support_minutes": 0, "target_on_minutes": 0,
                                    "night_minutes": 0})
        d["episodes"] += 1
        d["minutes"] += e["minutes"]
        d["durations"].append(e["minutes"])
        d["support_minutes"] += e["support_minutes"]
        d["target_on_minutes"] += e["target_on_minutes"]
        d["night_minutes"] += e["night_minutes"]
    for d in ep_types.values():
        d["median_duration"] = statistics.median(d.pop("durations"))

    variants = {}
    for name, kw in [("base_pl0.8_au0.2", {}), ("pl0.7", {"pl": 0.7}),
                     ("pl0.6", {"pl": 0.6}), ("pl0.5", {"pl": 0.5}),
                     ("au0.3", {"au": 0.3}), ("au0.4", {"au": 0.4}),
                     ("au0.5", {"au": 0.5}), ("pl0.7_au0.3", {"pl": 0.7, "au": 0.3}),
                     ("pl0.6_au0.4", {"pl": 0.6, "au": 0.4}),
                     ("pl_room0.6_only", {"pl_room": 0.6}),
                     ("pl_room0.7_only", {"pl_room": 0.7}),
                     ("au0.1_strict", {"au": 0.1}), ("pl0.9_strict", {"pl": 0.9}),
                     ("unc20", {"unc": 20}), ("unc45", {"unc": 45}),
                     ("ghostL0.3", {"gl": 0.3})]:
        variants[name] = dict(collections.Counter(decide(r, **kw) for r in norm))

    weak = {}
    for au in (0.3, 0.4, 0.5):
        newly = [r for r in norm if decide(r, au=au) == "absent" and r["decision"] == "abstain"]
        weak[f"newly_absent_au{au}"] = {
            "minutes": len(newly),
            "support_in_next15_frac": round(
                sum(support_within(r, 1, 16) for r in newly) / len(newly), 3) if newly else None}
    base_absent = [r for r in norm if r["decision"] == "absent"]
    weak["base_absent_support_in_next15_frac"] = round(
        sum(support_within(r, 1, 16) for r in base_absent) / len(base_absent), 3)
    for pl in (0.7, 0.6, 0.5):
        newly = [r for r in norm if decide(r, pl=pl) == "present" and r["decision"] == "abstain"]
        weak[f"newly_present_pl{pl}"] = {
            "minutes": len(newly),
            "support_now_frac": round(sum(r["support_activity"] for r in newly) / len(newly), 3),
            "support_in_prev15_frac": round(
                sum(support_within(r, -15, 0) for r in newly) / len(newly), 3),
            "support_in_next15_frac": round(
                sum(support_within(r, 1, 16) for r in newly) / len(newly), 3)}

    # Support-cessation -> absent delay (only when support stays off).
    delays, cessations = [], 0
    for i, r in enumerate(rows):
        if not (NORMAL_START <= r["dt"].date() <= NORMAL_END):
            continue
        if i > 0 and rows[i - 1]["support_activity"] and not r["support_activity"]:
            cessations += 1
            for j in range(i, min(i + 120, len(rows))):
                if rows[j]["support_activity"]:
                    break
                if rows[j]["decision"] == "absent":
                    delays.append(j - i)
                    break

    result = {
        "normal_minutes": len(norm),
        "decisions": dict(collections.Counter(r["decision"] for r in norm)),
        "abstain_minutes": len(ab),
        "abstain_by_target_support": counter(ab, lambda r: (r["target_state"], r["support_activity"])),
        "abstain_by_hour_band": counter(ab, lambda r: hour_band(r["dt"].hour)),
        "abstain_by_date": counter(ab, lambda r: str(r["dt"].date())),
        "abstain_by_state_run": counter(ab, lambda r: run_bin(r["state_run"])),
        "abstain_by_since_support": counter(ab, lambda r: since_bin(r["since_support"])),
        "abstain_by_room_width": counter(ab, lambda r: width_bin(r["room_U"] - r["room_L"])),
        "abstain_heuristic_class": counter(ab, heuristic_class),
        "abstain_room_L_median": round(statistics.median([r["room_L"] for r in ab]), 3),
        "abstain_room_U_median": round(statistics.median([r["room_U"] for r in ab]), 3),
        "abstain_room_width_median": round(
            statistics.median([r["room_U"] - r["room_L"] for r in ab]), 3),
        "abstain_near_present_L_in_[0.6,0.8)": sum(0.6 <= r["room_L"] < 0.8 for r in ab),
        "abstain_near_absent_U_in_(0.2,0.4]": sum(0.2 < r["room_U"] <= 0.4 for r in ab),
        "abstain_both_far_L<0.5_U>0.5": sum(r["room_L"] < 0.5 and r["room_U"] > 0.5 for r in ab),
        "abstain_night_22-05": sum(r["dt"].hour >= 22 or r["dt"].hour < 5 for r in ab),
        "abstain_mechanics_on": sum(r["mechanics_state"] == "on" for r in ab),
        "abstain_whole_room_on": sum(r["whole_room_state"] == "on" for r in ab),
        "episodes": {
            "count": len(eps),
            "per_day": round(len(eps) / 7, 1),
            "median_minutes": statistics.median([e["minutes"] for e in eps]),
            "max_minutes": max(e["minutes"] for e in eps),
            "minutes_in_episodes>=30": sum(e["minutes"] for e in eps if e["minutes"] >= 30),
            "by_before_after": ep_types,
        },
        "decision_by_since_support": {
            f"{lo}-{hi}": dict(collections.Counter(
                r["decision"] for r in norm if lo <= r["since_support"] <= hi))
            for lo, hi in [(0, 0), (1, 5), (6, 10), (11, 15), (16, 20),
                           (21, 30), (31, 45), (46, 60), (61, 10**9)]},
        "support_cessations": cessations,
        "cessation_to_absent_resolved": len(delays),
        "cessation_to_absent_median_min": statistics.median(delays) if delays else None,
        "threshold_variants": variants,
        "weak_label_checks": weak,
        "replication_mismatches": sum(decide(r) != r["decision"] for r in norm),
    }
    if zone == "balcony":
        ghost = [r for r in rows
                 if datetime(2026, 12, 19, 20, 16) <= r["dt"] <= datetime(2026, 12, 19, 21, 37)]
        result["ghost_2026-12-19_20:16-21:37"] = {}
        for name, kw in [("base", {}), ("pl0.7_au0.3", {"pl": 0.7, "au": 0.3}),
                         ("pl0.6_au0.4", {"pl": 0.6, "au": 0.4}),
                         ("unc20", {"unc": 20}), ("unc45", {"unc": 45})]:
            seq = [(r["dt"], decide(r, **kw)) for r in ghost]
            result["ghost_2026-12-19_20:16-21:37"][name] = {
                "counts": dict(collections.Counter(d for _, d in seq)),
                "first_abstain": next((str(t.time()) for t, d in seq if d == "abstain"), None),
                "first_suspect": next((str(t.time()) for t, d in seq if d == "suspect"), None),
                "first_absent": next((str(t.time()) for t, d in seq if d == "absent"), None),
            }
    return result


def main() -> None:
    data = {z: load(z) for z in ZONES}
    out = {z: analyze_zone(z, data[z]) for z in ZONES}
    ab = {z: {r["dt"] for r in data[z]
              if NORMAL_START <= r["dt"].date() <= NORMAL_END and r["decision"] == "abstain"}
          for z in ZONES}
    out["cross_zone"] = {
        "abstain_overlap_minutes": len(ab["balcony"] & ab["window"]),
        "abstain_union_minutes": len(ab["balcony"] | ab["window"]),
        "jaccard": round(len(ab["balcony"] & ab["window"]) / len(ab["balcony"] | ab["window"]), 3),
    }
    (RESULTS / "abstain-analysis.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    for z in ZONES:
        a = out[z]
        print(f"== {z}: abstain {a['abstain_minutes']}/{a['normal_minutes']} "
              f"({a['abstain_minutes']/a['normal_minutes']:.1%}), "
              f"episodes {a['episodes']['count']} (median {a['episodes']['median_minutes']} min, "
              f"max {a['episodes']['max_minutes']})")
        print("  heuristic:", a["abstain_heuristic_class"])
        print("  by since_support:", a["abstain_by_since_support"])
        print("  episode types:", {k: (v["episodes"], v["minutes"])
                                    for k, v in a["episodes"]["by_before_after"].items()})
        print("  variants abstain:", {k: v.get("abstain", 0)
                                      for k, v in a["threshold_variants"].items()})
    print("cross-zone:", out["cross_zone"])
    print(f"wrote {RESULTS / 'abstain-analysis.json'}")


if __name__ == "__main__":
    main()
