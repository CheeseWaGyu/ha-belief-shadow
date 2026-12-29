"""Freshness guard + asymmetric absent guard (addon 0.3.0, 2026-12-29).

Design: files/freshness-asymmetric-guard-2026-12-29.md. Ported from the
phase1a prototype (phase1a/guard.py) unchanged in semantics.

Motivating label: 2026-12-28 22:38 JST false absent (room [0.014, 0.032])
while the user was at the desk chair. Analysis showed the model alone
cancels absent in the first corroborating-ON minute; the persistence came
from an observation gap during add-on update / grant re-approval. Two
decision-layer guards, both downgrade-only:

1. Freshness guard: when observation liveness is stale, no decisive
   decision (absent / present / suspect) is emitted; abstain instead.
   "Liveness" means a confirmation that the subscription path is alive
   and current -- subscription connected AND a snapshot/status/
   observation receipt within the threshold. It deliberately does NOT
   mean "time since last state change": a quiet empty room legitimately
   produces no events for hours, and event-age would cancel absent
   permanently (measured in the design doc's backtest). The shim emits a
   60 s heartbeat status so a silent-but-connected path stays fresh and
   a dead path goes stale within the threshold.

2. Asymmetric absent guard: a corroborating zone observed ON cancels
   absent to abstain immediately, regardless of the interval. Return
   evidence acts faster than absence evidence. Present/suspect are
   unchanged; the guard never creates present.

Invariants (proved in lean/PhantomProbability/Guard.lean):
- support ON (known)  => guarded decision != absent
- stale               => guarded decision == abstain
- guard only downgrades: abstain stays abstain; a decisive output
  implies the unguarded decision was the same decisive value.
"""

from __future__ import annotations

from dataclasses import dataclass

DECISIVE = ("absent", "present", "suspect")

# Liveness threshold: companion entities expire after 2 min without a
# belief update; the tick is 1 min and the shim heartbeat is 60 s.
# 180 s = 3 ticks of missing liveness confirmation before decisive
# decisions stop. See design doc section 3.
DEFAULT_LIVENESS_THRESHOLD_SEC = 180.0


@dataclass(frozen=True)
class GuardInputs:
    support_activity: bool
    support_known: bool
    subscription_state: str  # "connected" | anything else
    # Seconds since last liveness confirmation (snapshot receipt, shim
    # status/heartbeat, or observation receipt). None = never confirmed
    # = stale.
    liveness_age_sec: float | None
    liveness_threshold_sec: float = DEFAULT_LIVENESS_THRESHOLD_SEC


def is_stale(inp: GuardInputs) -> bool:
    if inp.subscription_state != "connected":
        return True
    if inp.liveness_age_sec is None:
        return True
    return inp.liveness_age_sec > inp.liveness_threshold_sec


def apply_guards(decision: str, reason: str, inp: GuardInputs) -> tuple[str, str]:
    """Downgrade-only guard application. Returns (decision, reason)."""
    if is_stale(inp):
        if decision in DECISIVE:
            age = (
                "never confirmed"
                if inp.liveness_age_sec is None
                else f"liveness age {inp.liveness_age_sec:.0f}s "
                f"> {inp.liveness_threshold_sec:.0f}s"
            )
            return (
                "abstain",
                f"freshness guard: stale observation "
                f"(subscription {inp.subscription_state}, {age}); "
                f"was {decision}: {reason}",
            )
        return decision, reason
    if decision == "absent" and inp.support_known and inp.support_activity:
        return (
            "abstain",
            f"asymmetric guard: corroborating zone ON cancels absent; "
            f"was absent: {reason}",
        )
    return decision, reason
