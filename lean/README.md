# Phantom probability — Lean 4 core (Phase 2)

Formalisation of the mathematical core of the design in
`../files/design-philosophy-2026-12-27.md`, following the theorem
candidates in `../files/phase1-offline-prototype.md` §5.2.

**Lean core only — no Mathlib.** Everything is over `Rat` (exact
rational endpoints), so the project builds with a bare Lean toolchain
and no dependency download/build. The statements are the rational
instances of the real-number claims in the design document; nothing
here needs completeness, measure theory, or analysis.

## Layout

- `PhantomProbability/Basic.lean` — all definitions and theorems.
- `PhantomProbability.lean` — library root (imports `Basic`).
- `lakefile.toml`, `lean-toolchain` — Lake project, pinned toolchain.

## Build / proof check

Toolchain is installed under `~/workspace/tools/elan` (elan home),
not in the default `~/.elan`:

```sh
export ELAN_HOME=$HOME/workspace/tools/elan
export PATH=$ELAN_HOME/bin:$PATH
cd ~/workspace/goals/phantom-probability/lean
lake build
```

A successful `lake build` means every theorem below was checked by
the Lean kernel. To double-check there are no hidden `sorry`s:

```sh
grep -rn "sorry\|admit\|axiom" PhantomProbability/ PhantomProbability.lean
```

(only comments/docstrings should match, if anything).

## What is proved

1. **Phantom ring ≅ `Rat × Rat`**
   - `Phantom.ofPair_toPair`, `Phantom.toPair_ofPair`: endpoint map
     `φ(a + ℘ b) = (a, a + b)` is a bijection.
   - `Phantom.toPair_add`, `Phantom.toPair_mul`, `toPair_zero`,
     `toPair_one`, `toPair_neg`: addition/multiplication are
     componentwise under `φ`.
   - Ring laws: `add_comm`, `add_assoc`, `mul_comm`, `mul_assoc`,
     `left_distrib`, `zero_add`, `add_zero`, `one_mul`, `mul_one`,
     `add_neg_cancel`.
   - `Phantom.ignorance_zero_divisor`: `(0 + ℘ 1) * (1 - ℘ 1) = 0`
     with both factors nonzero — total ignorance is a zero divisor,
     so Bayes needs a side condition and `unknown` must be explicit.

2. **Interval normalisation and range preservation**
   - `Interval.ofPhantom_toPhantom`, `Interval.toPhantom_ofPhantom`:
     `[L, U] ↔ L + ℘ (U - L)` is a bijection (unique normal form).
   - `Phantom.isProb_iff_endpoints`: Izhakian–Izhakian's axiom for one
     event ⟺ both endpoints in `[0, 1]`.
   - `Interval.isProb_toPhantom_iff_endpoints`: normalised form is a
     phantom probability ⟺ both endpoints lie in `[0, 1]`.  (This
     does not include `L ≤ U` — negative distortion is a legitimate
     phantom probability — so ordering is imposed separately by
     `Interval.Valid`.)
   - `Interval.isProb_toPhantom_of_valid`: a valid interval
     (`0 ≤ L ≤ U ≤ 1`) normalises to a phantom probability.
   - `Phantom.isProb_compl`, `Phantom.isProb_mul`: complement and
     product of phantom probabilities stay phantom probabilities.
   - `Interval.valid_compl`, `Interval.contains_compl`,
     `Interval.valid_mul`, `Interval.contains_mul`: interval
     complement/product are valid and sound enclosures.
   - `Interval.width_nonneg`, `Interval.width_le_one`.

3. **Threshold decision rule** (`decideInterval lo hi tLo tHi`)
   - `decideInterval_present_iff`, `decideInterval_absent_iff`, `decideInterval_abstain_iff`:
     exact characterisations.
   - `decideInterval_abstain_of_straddle`: if the interval straddles the
     decision band (`lo < tHi` and `tLo < hi`; in particular
     `lo < t < hi` for a single threshold), the rule abstains.
   - `decideInterval_rank_mono_shift`: shifting both endpoints up never moves
     the judgement towards `absent` (`absent < abstain < present`).
   - `decideInterval_present_mono_lo`, `decideInterval_absent_mono_hi`: narrowing an
     interval preserves a decisive judgement. (The absent case needs
     the narrowed interval to still satisfy `lo' ≤ hi'`, because the
     present branch is checked first.)

4. **Bayes posterior and scenario envelope**
   - `posterior_mem_unit`: posterior ∈ `[0, 1]` given probability
     inputs and positive evidence denominator.
   - `posterior_mono_prior`: posterior is monotone in the prior for
     fixed likelihoods (cross-multiplied difference is exactly
     `(q - p) * l1 * l0`).
   - `posterior_mem_interval_of_prior_mem`: Bayes containment for a
     prior interval — true prior in `[pL, pU]` implies its posterior
     lies between the endpoint posteriors (fixed likelihoods;
     varying likelihoods too is not claimed).
   - `envelope_contains`, `envelope_lo_le_hi`: the finite scenario
     envelope `[min, max]` is a genuine interval containing every
     listed scenario's value.
   - `scenario_envelope_contains_posterior`: same, specialised to a
     list of (prior, likelihood, likelihood) scenarios.

## What is *not* proved here (honest scope)

- **Credal extremes vs scenario envelope.** `envelope_contains` says
  the envelope encloses the *listed* scenarios. It does not say the
  extremes over a whole parameter box are attained at listed/vertex
  scenarios; that needs model-specific monotonicity hypotheses
  (Phase 1 doc §5.2 item 1) and is not claimed.
- **Interval HMM forward containment** (§5.2 item 2): not attempted
  in this small core; it depends on the concrete Phase 1 transition
  structure.
- **Missing-observation invariance** (§5.2 item 4: unavailable must
  not move belief towards absent): this is a property of the update
  rule, not of the interval algebra; formalise once the Phase 1
  update is fixed in code.
- **Double-counting prevention by typing** (§5.2 item 5): design
  question, not a theorem of this core.
- Nothing here proves the FP2 fault model matches reality, HA/YAML
  semantics, or DB concurrency. Those belong to backtest, shadow
  mode, TLA+/SMT, and property-based tests per the design document.

## Verification result

- 2026-12-27: `lake build` succeeded (7 jobs, ~3 s) with Lean
  4.37.1 (`leanprover/lean4:v4.37.1`, elan 4.5.0, installed under
  `~/workspace/tools/elan`). 48 theorems in
  `PhantomProbability/Basic.lean`, **no `sorry`/`admit`** (grep
  clean).
- `#print axioms` on the headline theorems
  (`Phantom.toPair_mul`, `Interval.toPhantom_ofPhantom`,
  `decideInterval_abstain_of_straddle`,
  `decideInterval_rank_mono_shift`, `posterior_mem_unit`,
  `scenario_envelope_contains_posterior`) shows dependence only on
  the standard axioms `propext`, `Classical.choice`, `Quot.sound` —
  no `sorryAx`.
- One statement was caught false during formalisation and fixed:
  "normalised form is a phantom probability ⟺ interval is valid"
  fails because phantom probabilities allow negative distortion
  (`L > U`); see `isProb_toPhantom_iff_endpoints` above.
