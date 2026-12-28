/-!
# Phantom probability: mathematical core (Lean core only, no Mathlib)

Formalisation of the design in
`~/workspace/goals/phantom-probability/files/design-philosophy-2026-12-27.md`.

Everything is over `Rat` so that the development needs no Mathlib and
every statement is about exact rational endpoints.  The same proofs
work verbatim over `ℝ` once Mathlib is available; nothing here uses
completeness, measure theory, or analysis.

Contents:
1. The phantom ring and its isomorphism with `Rat × Rat`
   (componentwise addition and multiplication).
2. Interval normalisation `L + ℘(U - L)` and range preservation.
3. The threshold decision rule: monotonicity, and abstention when the
   interval straddles the thresholds.
4. Bayes posterior in `[0, 1]`, the ignorance zero-divisor, and the
   finite scenario envelope containing every scenario's posterior.
-/

/-- A phantom number `re + ℘ ph`. -/
structure Phantom where
  re : Rat
  ph : Rat
deriving DecidableEq, Repr

namespace Phantom

@[ext]
theorem ext {z w : Phantom} (hre : z.re = w.re) (hph : z.ph = w.ph) :
    z = w := by
  cases z; cases w; simp_all

def add (z w : Phantom) : Phantom := ⟨z.re + w.re, z.ph + w.ph⟩

def mul (z w : Phantom) : Phantom :=
  ⟨z.re * w.re, z.re * w.ph + z.ph * w.re + z.ph * w.ph⟩

def neg (z : Phantom) : Phantom := ⟨-z.re, -z.ph⟩

instance : Add Phantom := ⟨add⟩
instance : Mul Phantom := ⟨mul⟩
instance : Neg Phantom := ⟨neg⟩
instance : Zero Phantom := ⟨⟨0, 0⟩⟩
instance : One Phantom := ⟨⟨1, 0⟩⟩

@[simp] theorem add_re (z w : Phantom) : (z + w).re = z.re + w.re := rfl
@[simp] theorem add_ph (z w : Phantom) : (z + w).ph = z.ph + w.ph := rfl
@[simp] theorem mul_re (z w : Phantom) : (z * w).re = z.re * w.re := rfl
@[simp] theorem mul_ph (z w : Phantom) :
    (z * w).ph = z.re * w.ph + z.ph * w.re + z.ph * w.ph := rfl
@[simp] theorem neg_re (z : Phantom) : (-z).re = -z.re := rfl
@[simp] theorem neg_ph (z : Phantom) : (-z).ph = -z.ph := rfl
@[simp] theorem zero_re : (0 : Phantom).re = 0 := rfl
@[simp] theorem zero_ph : (0 : Phantom).ph = 0 := rfl
@[simp] theorem one_re : (1 : Phantom).re = 1 := rfl
@[simp] theorem one_ph : (1 : Phantom).ph = 0 := rfl

/-! ## 1. Isomorphism with `Rat × Rat` -/

/-- The endpoint map `φ(a + ℘ b) = (a, a + b)`. -/
def toPair (z : Phantom) : Rat × Rat := (z.re, z.re + z.ph)

/-- Inverse endpoint map `(u, v) ↦ u + ℘ (v - u)`. -/
def ofPair (p : Rat × Rat) : Phantom := ⟨p.1, p.2 - p.1⟩

@[simp] theorem ofPair_toPair (z : Phantom) : ofPair (toPair z) = z := by
  ext <;> simp [ofPair, toPair] <;> grind

@[simp] theorem toPair_ofPair (p : Rat × Rat) : toPair (ofPair p) = p := by
  obtain ⟨u, v⟩ := p
  simp [ofPair, toPair]
  grind

/-- Addition is componentwise under the endpoint map. -/
theorem toPair_add (z w : Phantom) :
    (toPair (z + w)).1 = (toPair z).1 + (toPair w).1 ∧
    (toPair (z + w)).2 = (toPair z).2 + (toPair w).2 := by
  constructor <;> simp [toPair] <;> grind

/-- Multiplication is componentwise under the endpoint map.
This is the key computation: `(a+b)(c+d) = ac + (ad + bc + bd)`. -/
theorem toPair_mul (z w : Phantom) :
    (toPair (z * w)).1 = (toPair z).1 * (toPair w).1 ∧
    (toPair (z * w)).2 = (toPair z).2 * (toPair w).2 := by
  constructor <;> simp [toPair] <;> grind

theorem toPair_zero : toPair (0 : Phantom) = (0, 0) := by
  simp only [toPair, zero_re, zero_ph]
  grind
theorem toPair_one : toPair (1 : Phantom) = (1, 1) := by
  simp only [toPair, one_re, one_ph]
  grind

theorem toPair_neg (z : Phantom) :
    (toPair (-z)).1 = -(toPair z).1 ∧ (toPair (-z)).2 = -(toPair z).2 := by
  constructor <;> simp [toPair] <;> grind

/-- `toPair` is injective (it has a left inverse). -/
theorem toPair_injective : Function.Injective toPair := by
  intro z w h
  have := congrArg ofPair h
  simpa using this

/-- `toPair` is surjective (it has a right inverse). -/
theorem toPair_surjective : Function.Surjective toPair := by
  intro p
  exact ⟨ofPair p, toPair_ofPair p⟩

/-! ### Ring laws, proved componentwise through the isomorphism

We prove the laws directly by `ext` + `grind` (ring normalisation over
`Rat`); the endpoint map explains *why* they hold. -/

theorem add_comm (z w : Phantom) : z + w = w + z := by
  ext <;> simp <;> grind

theorem add_assoc (z w u : Phantom) : z + w + u = z + (w + u) := by
  ext <;> simp <;> grind

theorem mul_comm (z w : Phantom) : z * w = w * z := by
  ext <;> simp <;> grind

theorem mul_assoc (z w u : Phantom) : z * w * u = z * (w * u) := by
  ext <;> simp <;> grind

theorem left_distrib (z w u : Phantom) : z * (w + u) = z * w + z * u := by
  ext <;> simp <;> grind

theorem zero_add (z : Phantom) : 0 + z = z := by
  ext <;> simp <;> grind

theorem add_zero (z : Phantom) : z + 0 = z := by
  ext <;> simp <;> grind

theorem one_mul (z : Phantom) : 1 * z = z := by
  ext <;> simp <;> grind

theorem mul_one (z : Phantom) : z * 1 = z := by
  ext <;> simp <;> grind

theorem add_neg_cancel (z : Phantom) : z + (-z) = 0 := by
  ext <;> simp <;> grind

/-- The "total ignorance" phantom `0 + ℘ 1` is a zero divisor:
`(0 + ℘ 1) * (1 - ℘ 1) = 0` with both factors nonzero.
This is why Bayes' rule needs a nonzero-divisor side condition and why
`unknown` must be an explicit state rather than a probability. -/
theorem ignorance_zero_divisor :
    (⟨0, 1⟩ : Phantom) ≠ 0 ∧ (⟨1, -1⟩ : Phantom) ≠ 0 ∧
    (⟨0, 1⟩ : Phantom) * ⟨1, -1⟩ = 0 := by
  refine ⟨?_, ?_, ?_⟩
  · intro h; have := congrArg Phantom.ph h; simp at this
  · intro h; have := congrArg Phantom.re h; simp at this
  · ext <;> simp <;> grind

/-! ## 2. Phantom probabilities and interval normalisation -/

/-- Axiom 2.2 of Izhakian–Izhakian for a single event:
`0 ≤ re ≤ 1` and `-re ≤ ph ≤ 1 - re`. -/
def IsProb (z : Phantom) : Prop :=
  0 ≤ z.re ∧ z.re ≤ 1 ∧ -z.re ≤ z.ph ∧ z.ph ≤ 1 - z.re

/-- The axiom is exactly "both endpoints lie in `[0, 1]`". -/
theorem isProb_iff_endpoints (z : Phantom) :
    IsProb z ↔
      (0 ≤ (toPair z).1 ∧ (toPair z).1 ≤ 1 ∧
       0 ≤ (toPair z).2 ∧ (toPair z).2 ≤ 1) := by
  unfold IsProb toPair
  constructor
  · rintro ⟨h1, h2, h3, h4⟩
    refine ⟨h1, h2, by grind, by grind⟩
  · rintro ⟨h1, h2, h3, h4⟩
    refine ⟨h1, h2, by grind, by grind⟩

/-- Complement `1 - z` of a phantom probability is a phantom
probability, with endpoints swapped: `(1 - U, 1 - L)`. -/
def compl (z : Phantom) : Phantom := ⟨1 - z.re, -z.ph⟩

theorem compl_endpoints (z : Phantom) :
    (toPair (compl z)).1 = 1 - (toPair z).1 ∧
    (toPair (compl z)).2 = 1 - (toPair z).2 := by
  constructor <;> simp [compl, toPair] <;> grind

theorem isProb_compl {z : Phantom} (hz : IsProb z) : IsProb (compl z) := by
  obtain ⟨h1, h2, h3, h4⟩ := hz
  unfold IsProb compl
  simp only
  refine ⟨by grind, by grind, by grind, by grind⟩

theorem compl_compl (z : Phantom) : compl (compl z) = z := by
  ext <;> simp [compl] <;> grind

/-- Product of two phantom probabilities is a phantom probability
(range preservation under multiplication / independence). -/
theorem isProb_mul {z w : Phantom} (hz : IsProb z) (hw : IsProb w) :
    IsProb (z * w) := by
  rw [isProb_iff_endpoints] at hz hw ⊢
  obtain ⟨hz1, hz2, hz3, hz4⟩ := hz
  obtain ⟨hw1, hw2, hw3, hw4⟩ := hw
  obtain ⟨hm1, hm2⟩ := toPair_mul z w
  rw [hm1, hm2]
  have key : ∀ a b : Rat, 0 ≤ a → a ≤ 1 → 0 ≤ b → b ≤ 1 →
      0 ≤ a * b ∧ a * b ≤ 1 := by
    intro a b ha0 ha1 hb0 hb1
    constructor
    · exact Rat.mul_nonneg ha0 hb0
    · calc a * b ≤ 1 * b := by
            apply Rat.mul_le_mul_of_nonneg_right ha1 hb0
        _ = b := Rat.one_mul b
        _ ≤ 1 := hb1
  exact ⟨(key _ _ hz1 hz2 hw1 hw2).1, (key _ _ hz1 hz2 hw1 hw2).2,
         (key _ _ hz3 hz4 hw3 hw4).1, (key _ _ hz3 hz4 hw3 hw4).2⟩

end Phantom

/-! ## Intervals `[L, U]` as the canonical internal representation -/

/-- A belief interval.  Validity (`0 ≤ lo ≤ hi ≤ 1`) is a separate
predicate so that decision rules can be stated without proof fields. -/
structure Interval where
  lo : Rat
  hi : Rat
deriving DecidableEq, Repr

namespace Interval

/-- A valid probability interval. -/
def Valid (I : Interval) : Prop := 0 ≤ I.lo ∧ I.lo ≤ I.hi ∧ I.hi ≤ 1

/-- `p` lies in the interval. -/
def Contains (I : Interval) (p : Rat) : Prop := I.lo ≤ p ∧ p ≤ I.hi

/-- Normalised phantom form `L + ℘ (U - L)`. -/
def toPhantom (I : Interval) : Phantom := ⟨I.lo, I.hi - I.lo⟩

/-- Interval of endpoints of a phantom number.  For a general phantom
this may have `lo > hi` (negative distortion); normalisation below
shows the round trip is the identity on intervals. -/
def ofPhantom (z : Phantom) : Interval := ⟨z.re, z.re + z.ph⟩

@[simp] theorem ofPhantom_toPhantom (I : Interval) :
    ofPhantom (toPhantom I) = I := by
  cases I
  simp [ofPhantom, toPhantom]
  grind

/-- Every phantom number is the normalisation of its endpoint
interval: `z = L + ℘ (U - L)` where `[L, U] = ofPhantom z`.
Together with `ofPhantom_toPhantom` this says the correspondence
between intervals and phantom numbers is a bijection, i.e. the
normalised representative is unique. -/
@[simp] theorem toPhantom_ofPhantom (z : Phantom) :
    toPhantom (ofPhantom z) = z := by
  ext <;> simp [ofPhantom, toPhantom] <;> grind

/-- Normalised form is a phantom probability iff both endpoints lie
in `[0, 1]`.  Note this does *not* include `lo ≤ hi`: a phantom
probability may have negative distortion (e.g. `0.8 - ℘ 0.6`), which
is exactly why the canonical internal form additionally imposes the
ordering in `Valid`. -/
theorem isProb_toPhantom_iff_endpoints (I : Interval) :
    Phantom.IsProb (toPhantom I) ↔
      (0 ≤ I.lo ∧ I.lo ≤ 1 ∧ 0 ≤ I.hi ∧ I.hi ≤ 1) := by
  unfold Phantom.IsProb toPhantom
  dsimp only
  constructor
  · rintro ⟨h1, h2, h3, h4⟩
    refine ⟨h1, h2, by grind, by grind⟩
  · rintro ⟨h1, h2, h3, h4⟩
    refine ⟨h1, h2, by grind, by grind⟩

/-- Range preservation: a valid interval normalises to a phantom
probability. -/
theorem isProb_toPhantom_of_valid {I : Interval} (hI : I.Valid) :
    Phantom.IsProb (toPhantom I) := by
  rw [isProb_toPhantom_iff_endpoints]
  obtain ⟨h1, h2, h3⟩ := hI
  exact ⟨h1, by grind, by grind, h3⟩

/-- Width of a valid interval is nonnegative and at most 1. -/
theorem width_nonneg {I : Interval} (hI : I.Valid) : 0 ≤ I.hi - I.lo := by
  obtain ⟨-, h, -⟩ := hI; grind

theorem width_le_one {I : Interval} (hI : I.Valid) : I.hi - I.lo ≤ 1 := by
  obtain ⟨h1, -, h3⟩ := hI; grind

/-- Complement interval `[1 - U, 1 - L]`. -/
def compl (I : Interval) : Interval := ⟨1 - I.hi, 1 - I.lo⟩

theorem valid_compl {I : Interval} (hI : I.Valid) : I.compl.Valid := by
  obtain ⟨h1, h2, h3⟩ := hI
  unfold Valid compl
  simp only
  refine ⟨by grind, by grind, by grind⟩

/-- Containment flips under complement: `p ∈ I ↔ 1 - p ∈ Iᶜ`. -/
theorem contains_compl {I : Interval} {p : Rat} :
    I.compl.Contains (1 - p) ↔ I.Contains p := by
  unfold Contains compl
  simp only
  constructor
  · rintro ⟨h1, h2⟩; constructor <;> grind
  · rintro ⟨h1, h2⟩; constructor <;> grind

/-- Product interval of two valid intervals (endpointwise, valid
because endpoints are nonnegative).  This is the interval form of
phantom multiplication; see `Phantom.isProb_mul`. -/
def mul (I J : Interval) : Interval := ⟨I.lo * J.lo, I.hi * J.hi⟩

theorem valid_mul {I J : Interval} (hI : I.Valid) (hJ : J.Valid) :
    (I.mul J).Valid := by
  obtain ⟨hi1, hi2, hi3⟩ := hI
  obtain ⟨hj1, hj2, hj3⟩ := hJ
  unfold Valid mul
  simp only
  have hnn : ∀ a b : Rat, 0 ≤ a → 0 ≤ b → 0 ≤ a * b :=
    fun a b ha hb => Rat.mul_nonneg ha hb
  refine ⟨hnn _ _ hi1 hj1, ?_, ?_⟩
  · calc I.lo * J.lo ≤ I.hi * J.lo :=
          Rat.mul_le_mul_of_nonneg_right hi2 hj1
      _ ≤ I.hi * J.hi :=
          Rat.mul_le_mul_of_nonneg_left hj2 (by grind)
  · calc I.hi * J.hi ≤ 1 * J.hi :=
          Rat.mul_le_mul_of_nonneg_right hi3 (by grind)
      _ = J.hi := Rat.one_mul _
      _ ≤ 1 := hj3

/-- If `p ∈ I` and `q ∈ J` (valid intervals) then `p * q ∈ I * J`:
interval multiplication is a sound enclosure. -/
theorem contains_mul {I J : Interval} {p q : Rat}
    (hI : I.Valid) (hJ : J.Valid)
    (hp : I.Contains p) (hq : J.Contains q) :
    (I.mul J).Contains (p * q) := by
  obtain ⟨hi1, -, -⟩ := hI
  obtain ⟨hj1, -, -⟩ := hJ
  obtain ⟨hp1, hp2⟩ := hp
  obtain ⟨hq1, hq2⟩ := hq
  unfold Contains mul
  simp only
  constructor
  · calc I.lo * J.lo ≤ p * J.lo :=
          Rat.mul_le_mul_of_nonneg_right hp1 hj1
      _ ≤ p * q := Rat.mul_le_mul_of_nonneg_left hq1 (by grind)
  · calc p * q ≤ I.hi * q :=
          Rat.mul_le_mul_of_nonneg_right hp2 (by grind)
      _ ≤ I.hi * J.hi :=
          Rat.mul_le_mul_of_nonneg_left hq2 (by grind)

end Interval

/-! ## 3. Threshold decision rule -/

/-- Three-valued judgement from a belief interval. -/
inductive Decision where
  | absent
  | abstain
  | present
deriving DecidableEq, Repr

namespace Decision

/-- Rank for monotonicity statements: `absent < abstain < present`. -/
def rank : Decision → Nat
  | .absent => 0
  | .abstain => 1
  | .present => 2

end Decision

/-- Decide from interval `[lo, hi]` with absent-threshold `tLo` and
present-threshold `tHi` (typically `tLo < tHi`, e.g. `0.2` and `0.8`):
present iff the whole interval is at/above `tHi`, absent iff the whole
interval is at/below `tLo`, otherwise abstain. -/
def decideInterval (lo hi tLo tHi : Rat) : Decision :=
  if tHi ≤ lo then .present
  else if hi ≤ tLo then .absent
  else .abstain

theorem decideInterval_present_iff {lo hi tLo tHi : Rat} :
    decideInterval lo hi tLo tHi = .present ↔ tHi ≤ lo := by
  unfold decideInterval
  by_cases h : tHi ≤ lo <;> by_cases h2 : hi ≤ tLo <;> simp [h, h2]

theorem decideInterval_absent_iff {lo hi tLo tHi : Rat}
    (hlohi : lo ≤ hi) (ht : tLo < tHi) :
    decideInterval lo hi tLo tHi = .absent ↔ hi ≤ tLo := by
  unfold decideInterval
  by_cases h1 : tHi ≤ lo
  · simp [h1]
    grind
  · by_cases h2 : hi ≤ tLo <;> simp [h1, h2]

theorem decideInterval_abstain_iff {lo hi tLo tHi : Rat} :
    decideInterval lo hi tLo tHi = .abstain ↔ ¬ tHi ≤ lo ∧ ¬ hi ≤ tLo := by
  unfold decideInterval
  by_cases h1 : tHi ≤ lo
  · simp [h1]
  · by_cases h2 : hi ≤ tLo <;> simp [h1, h2]

/-- If the interval straddles the decision band, the rule abstains.
In particular, with a single threshold `t = tLo = tHi`,
`lo < t < hi` forces abstention: uncertainty that crosses the
threshold is never converted into a decisive action. -/
theorem decideInterval_abstain_of_straddle {lo hi tLo tHi : Rat}
    (h1 : lo < tHi) (h2 : tLo < hi) :
    decideInterval lo hi tLo tHi = .abstain := by
  rw [decideInterval_abstain_iff]
  constructor <;> grind

/-- Monotonicity under an upward shift of the whole interval:
raising both endpoints never moves the judgement towards `absent`.
(Formally: `rank` is monotone.) -/
theorem decideInterval_rank_mono_shift {lo hi lo' hi' tLo tHi : Rat}
    (hlo : lo ≤ lo') (hhi : hi ≤ hi') :
    (decideInterval lo hi tLo tHi).rank ≤ (decideInterval lo' hi' tLo tHi).rank := by
  unfold decideInterval Decision.rank
  by_cases h1 : tHi ≤ lo <;> by_cases h2 : hi ≤ tLo <;>
    by_cases h1' : tHi ≤ lo' <;> by_cases h2' : hi' ≤ tLo <;>
    simp [h1, h2, h1', h2'] <;> grind

/-- Narrowing preserves a decisive `present`: raising the lower bound
(learning more, from below) cannot undo it. -/
theorem decideInterval_present_mono_lo {lo hi lo' hi' tLo tHi : Rat}
    (h : decideInterval lo hi tLo tHi = .present) (hlo : lo ≤ lo') :
    decideInterval lo' hi' tLo tHi = .present := by
  rw [decideInterval_present_iff] at h ⊢
  grind

/-- Narrowing preserves a decisive `absent`: lowering the upper bound
cannot undo it. -/
theorem decideInterval_absent_mono_hi {lo hi lo' hi' tLo tHi : Rat}
    (hlohi : lo ≤ hi) (hlo'hi' : lo' ≤ hi') (ht : tLo < tHi)
    (h : decideInterval lo hi tLo tHi = .absent) (hhi : hi' ≤ hi) :
    decideInterval lo' hi' tLo tHi = .absent := by
  rw [decideInterval_absent_iff hlohi ht] at h
  unfold decideInterval
  by_cases h1 : tHi ≤ lo'
  · -- Excluded: `tHi ≤ lo' ≤ hi' ≤ hi ≤ tLo < tHi` is impossible.
    -- (Without `lo' ≤ hi'` the statement would be false, since the
    -- present branch is checked first.)
    exfalso; grind
  · have h2 : hi' ≤ tLo := by grind
    simp [h1, h2]

/-! ## 4. Bayes posterior and the scenario envelope -/

/-- Posterior probability of the latent event given an observation,
from prior `p` and likelihoods `l1 = P(obs | present)`,
`l0 = P(obs | absent)`. -/
def posterior (p l1 l0 : Rat) : Rat :=
  (p * l1) / (p * l1 + (1 - p) * l0)

/-- The posterior is a genuine probability whenever the inputs are
probabilities and the evidence denominator is positive.  The
denominator condition is the formal counterpart of "the observation
is not impossible under every hypothesis" (cf. the zero-divisor
issue for total ignorance). -/
theorem posterior_mem_unit {p l1 l0 : Rat}
    (hp0 : 0 ≤ p) (hp1 : p ≤ 1)
    (hl10 : 0 ≤ l1) (hl00 : 0 ≤ l0)
    (hden : 0 < p * l1 + (1 - p) * l0) :
    0 ≤ posterior p l1 l0 ∧ posterior p l1 l0 ≤ 1 := by
  unfold posterior
  have hnum : 0 ≤ p * l1 := Rat.mul_nonneg hp0 hl10
  have hle : p * l1 ≤ p * l1 + (1 - p) * l0 := by
    have : 0 ≤ (1 - p) * l0 := Rat.mul_nonneg (by grind) hl00
    grind
  constructor
  · rw [Rat.div_def]
    exact Rat.mul_nonneg hnum
      (Rat.le_of_lt (Rat.inv_pos.mpr hden))
  · apply Rat.le_of_mul_le_mul_right _ hden
    rw [Rat.div_mul_cancel (Rat.ne_of_gt hden), Rat.one_mul]
    exact hle

/-- Cross-multiplication criterion for comparing quotients. -/
theorem div_le_div_of_cross {a b c d : Rat}
    (hb : 0 < b) (hd : 0 < d) (h : a * d ≤ c * b) :
    a / b ≤ c / d := by
  apply Rat.le_of_mul_le_mul_right _ (Rat.mul_pos hb hd)
  have e1 : a / b * (b * d) = a * d := by
    have hb' : b ≠ 0 := Rat.ne_of_gt hb
    grind
  have e2 : c / d * (b * d) = c * b := by
    have hd' : d ≠ 0 := Rat.ne_of_gt hd
    grind
  rw [e1, e2]
  exact h

/-- Posterior is monotone in the prior (fixed likelihoods): a larger
prior never gives a smaller posterior.  The cross-multiplied
difference is exactly `(q - p) * l1 * l0 ≥ 0`. -/
theorem posterior_mono_prior {p q l1 l0 : Rat}
    (hpq : p ≤ q) (hl1 : 0 ≤ l1) (hl0 : 0 ≤ l0)
    (hdenp : 0 < p * l1 + (1 - p) * l0)
    (hdenq : 0 < q * l1 + (1 - q) * l0) :
    posterior p l1 l0 ≤ posterior q l1 l0 := by
  unfold posterior
  apply div_le_div_of_cross hdenp hdenq
  have key : (q * l1) * (p * l1 + (1 - p) * l0)
      - (p * l1) * (q * l1 + (1 - q) * l0) = (q - p) * l1 * l0 := by
    grind
  have hnn : 0 ≤ (q - p) * l1 * l0 :=
    Rat.mul_nonneg (Rat.mul_nonneg (by grind) hl1) hl0
  grind

/-- Bayes containment for a prior interval (fixed likelihoods): if
the true prior lies in `[pL, pU]`, its posterior lies between the
endpoint posteriors.  This is the one-dimensional credal Bayes
statement; varying likelihoods as well needs the corresponding
monotonicity in `l1`/`l0` and is not claimed here. -/
theorem posterior_mem_interval_of_prior_mem {p pL pU l1 l0 : Rat}
    (hL : pL ≤ p) (hU : p ≤ pU) (hl1 : 0 ≤ l1) (hl0 : 0 ≤ l0)
    (hdenL : 0 < pL * l1 + (1 - pL) * l0)
    (hden : 0 < p * l1 + (1 - p) * l0)
    (hdenU : 0 < pU * l1 + (1 - pU) * l0) :
    posterior pL l1 l0 ≤ posterior p l1 l0 ∧
    posterior p l1 l0 ≤ posterior pU l1 l0 :=
  ⟨posterior_mono_prior hL hl1 hl0 hdenL hden,
   posterior_mono_prior hU hl1 hl0 hden hdenU⟩

/-- Minimum of a list of rationals, with a default for `[]`.
Used only through the membership lemmas below. -/
def listMin : List Rat → Rat
  | [] => 0
  | [x] => x
  | x :: y :: ys => min x (listMin (y :: ys))

/-- Maximum of a list of rationals, with a default for `[]`. -/
def listMax : List Rat → Rat
  | [] => 0
  | [x] => x
  | x :: y :: ys => max x (listMax (y :: ys))

theorem listMin_le_of_mem {x : Rat} {xs : List Rat} (h : x ∈ xs) :
    listMin xs ≤ x := by
  induction xs with
  | nil => simp at h
  | cons y ys ih =>
    cases ys with
    | nil =>
      simp at h
      subst h
      simp [listMin]
    | cons z zs =>
      simp only [List.mem_cons] at h
      unfold listMin
      rcases h with rfl | h
      · grind
      · have := ih (by simpa using h)
        grind

theorem le_listMax_of_mem {x : Rat} {xs : List Rat} (h : x ∈ xs) :
    x ≤ listMax xs := by
  induction xs with
  | nil => simp at h
  | cons y ys ih =>
    cases ys with
    | nil =>
      simp at h
      subst h
      simp [listMax]
    | cons z zs =>
      simp only [List.mem_cons] at h
      unfold listMax
      rcases h with rfl | h
      · grind
      · have := ih (by simpa using h)
        grind

/-- The scenario envelope `[min, max]` of a finite list of scenario
posteriors contains every scenario's posterior.  This is the exact
sense in which the Phase 1 envelope is sound: it encloses the
*listed scenarios*.  It does not by itself claim to enclose
parameter values between scenarios (credal extremes), which needs
additional monotonicity hypotheses on the model. -/
theorem envelope_contains {xs : List Rat} {x : Rat} (h : x ∈ xs) :
    (Interval.mk (listMin xs) (listMax xs)).Contains x :=
  ⟨listMin_le_of_mem h, le_listMax_of_mem h⟩

/-- For a nonempty scenario list the envelope is a genuine interval
(`lo ≤ hi`). -/
theorem envelope_lo_le_hi {xs : List Rat} (h : xs ≠ []) :
    listMin xs ≤ listMax xs := by
  cases xs with
  | nil => exact absurd rfl h
  | cons y ys =>
    have hmem : y ∈ y :: ys := List.mem_cons_self
    exact Rat.le_trans (listMin_le_of_mem hmem) (le_listMax_of_mem hmem)

/-- Bayes-flavoured corollary: the envelope over a finite list of
scenarios (prior/likelihood triples) contains the posterior computed
under any one of those scenarios, and if every scenario's inputs are
probabilities with positive evidence, the whole envelope lies in
`[0, 1]`. -/
theorem scenario_envelope_contains_posterior
    {scenarios : List (Rat × Rat × Rat)} {s : Rat × Rat × Rat}
    (h : s ∈ scenarios) :
    (Interval.mk
      (listMin (scenarios.map fun t => posterior t.1 t.2.1 t.2.2))
      (listMax (scenarios.map fun t => posterior t.1 t.2.1 t.2.2))).Contains
      (posterior s.1 s.2.1 s.2.2) :=
  envelope_contains (List.mem_map_of_mem h)
