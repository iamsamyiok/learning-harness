"""
verifier.py
============
Part 2: an automated verification method -- "counterfactual memory
perturbation + invariant conservation + differential oracle" -- implemented as
a runnable framework and applied to `memory_generalization.py`.
What is actually new here (and what is not)
--------------------------------------------
This is **not** claimed to be a fundamentally new verification paradigm --
each ingredient individually has prior art:
  - Metamorphic/invariant checking is well known (metamorphic testing).
  - Counterfactual perturbation of inputs is the basis of mutation testing
    and adversarial/robustness testing.
  - Differential testing (comparing two implementations/paths that should
    agree) is a classic oracle technique for problems with no direct oracle.
  - Delta-debugging (ddmin) for counterexample minimization is a known
    technique from automated debugging.
What *is* distinctive about the combination used here, specifically tailored
to a stateful memory-generalization module where there is no simple
input->expected-output oracle:
1. The "cases" are not random (input, expected-output) pairs -- they are
   *(baseline-state, counterfactually-perturbed-state)* pairs. A perturbation
   asks "what if one more contradicting memory had been written?", "what if
   time had passed?", "what if a memory were duplicated or removed?". The
   oracle is never "the output equals X" but "the *relationship* between
   baseline and perturbed state must satisfy an invariant" (e.g. "adding a
   contradiction must not raise confidence"). This sidesteps the usual
   oracle problem for a system whose whole purpose is to produce *subjective,
   non-fixed* outputs (confidences/decisions), by only requiring the
   *direction* of change to be invariant-conformant, not the exact value.
2. The differential oracle compares two *internal execution paths of the same
   module* (incremental vs batch rule induction) rather than two independent
   implementations -- useful specifically because the module exposes both an
   incremental and a batch API that are documented to agree; this is cheaper
   than building/maintaining a second reference implementation while still
   catching a real class of bugs (state-update order dependence).
3. Counterexamples are automatically minimized via a simplified ddmin applied
   to the *episode list*, which (unlike minimizing a generic string/byte
   input) preserves domain semantics (still a list of valid Episode specs),
   so a human can read the 1-2 episode minimal reproduction directly.
Where this method does and does not apply (its boundary)
-----------------------------------------------------------
- Applicable: stateful systems with (a) a notion of "the same scenario, one
  thing counterfactually changed" and (b) invariants that are properties of
  *how* state should change, not just of a single output in isolation. Memory
  systems, caches, schedulers, incremental/streaming aggregations, access
  control after a policy change, etc. are all good fits.
- Not a replacement for unit tests (which pin exact expected values for
  specific known scenarios), property-based tests (which explore the input
  space more broadly and automatically shrink on a single input, not a
  before/after pair), or fuzz/mutation testing of the *implementation's code*
  (this method mutates the SUT only via a few hand-written "mutants" used to
  self-validate the verifier itself -- it does not generate code mutants
  automatically the way a mutation-testing tool does).
- Weak spot: invariants must be hand-specified; a bug that violates no stated
  invariant will not be caught (same limitation as any property-based/
  metamorphic approach -- it is only as good as the invariants chosen).
- Weak spot: the differential oracle (incremental vs batch) only catches bugs
  where the two paths *should* agree by the module's own contract; it cannot
  detect a bug that is consistently present in both paths.
Framework structure
---------------------
- `EpisodeSpec` + `gen_episode_spec` / `gen_scenario`: deterministic (seeded)
  random generation of episode scenarios.
- `perturb_*`: counterfactual perturbations of a scenario.
- `invariant_*`: invariant checks (single-state and baseline-vs-perturbed).
- `differential_incremental_vs_batch`: the differential oracle.
- `run_case`: executes one scenario (+ optional perturbation) against a given
  store implementation and returns a structured `CaseReport` of all
  invariant/oracle checks.
- `minimize_counterexample`: simplified ddmin over the episode list.
- `run_verification_suite`: top-level driver -- generates N cases from a
  seed, runs them all, aggregates a structured judgment report.
- `Mutant*` store subclasses: hand-injected defects in the SUT, used only to
  validate that the verifier itself can detect each defect class (see
  `test_verifier.py`).
"""
import dataclasses
import random
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Set, Tuple, Type
from learning_harness.evaluation.quick_memory_generalization import (
    compute_signature,
    DEFAULT_SENSITIVE_KEYS,
    MemoryGeneralizationStore,
    SemanticRule,
)
# --------------------------------------------------------------------------
# Scenario generation
# --------------------------------------------------------------------------
ACTIONS = ["approve_request", "flag_transaction", "recommend_item"]
ENTITY_TYPE_POOL = {"user": "PERSON", "item": "PRODUCT", "merchant": "ORG"}
CATEGORICAL_KEYS = {"day_of_week": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
                     "risk_level": ["low", "medium", "high"]}
OUTCOMES = ["allow", "deny"]

@dataclass


class EpisodeSpec:
    action: str
    context: Dict[str, Any]
    entity_types: Dict[str, str]
    outcome: str
    source: str
    sensitive_keys: Set[str]
    timestamp: float
    episode_id: str


def gen_episode_spec(rng: random.Random, idx: int, base_time: float,
                      force_action: Optional[str] = None,
                      force_outcome: Optional[str] = None,
                      force_cat: Optional[Tuple[str, str]] = None) -> EpisodeSpec:
    action = force_action or rng.choice(ACTIONS)
    entity_key = rng.choice(list(ENTITY_TYPE_POOL))
    entity_type = ENTITY_TYPE_POOL[entity_key]
    if force_cat is not None:
        cat_key, cat_val = force_cat
    else:
        cat_key = rng.choice(list(CATEGORICAL_KEYS))
        cat_val = rng.choice(CATEGORICAL_KEYS[cat_key])
    outcome = force_outcome or rng.choice(OUTCOMES)
    context = {
        entity_key: f"entity_{rng.randint(0, 9999)}",
        cat_key: cat_val,
        "email": f"user{rng.randint(0, 9999)}@example.com",  # always-sensitive key
    }
    return EpisodeSpec(
        action=action,
        context=context,
        entity_types={entity_key: entity_type},
        outcome=outcome,
        source=f"sim_{idx}",
        sensitive_keys=set(),
        timestamp=base_time + idx,
        episode_id=f"ep_{idx}_{rng.randint(0, 999999)}",
    )


def gen_scenario(rng: random.Random, n_episodes: int, base_time: float = 1_700_000_000.0) -> List[EpisodeSpec]:
    """Generate a *coherent* scenario: several episodes sharing one
    (action, abstracted-pattern) signature with a consistent outcome, so that
    a real rule is guaranteed to be inducible (useful as a perturbation base)."""
    action = rng.choice(ACTIONS)
    cat_key = rng.choice(list(CATEGORICAL_KEYS))
    cat_val = rng.choice(CATEGORICAL_KEYS[cat_key])
    outcome = rng.choice(OUTCOMES)
    specs = []
    for idx in range(n_episodes):
        specs.append(
            gen_episode_spec(rng, idx, base_time, force_action=action,
                              force_outcome=outcome, force_cat=(cat_key, cat_val))
        )
    return specs


def _write_all(store: MemoryGeneralizationStore, specs: List[EpisodeSpec]) -> None:
    for spec in specs:
        store.write_episode(
            action=spec.action, context=spec.context, outcome=spec.outcome,
            entity_types=spec.entity_types, source=spec.source,
            sensitive_keys=spec.sensitive_keys, timestamp=spec.timestamp,
            episode_id=spec.episode_id,
        )


def build_store(store_cls: Type[MemoryGeneralizationStore], specs: List[EpisodeSpec],
                 clock, half_life_days: float = 30.0) -> MemoryGeneralizationStore:
    store = store_cls(clock=clock, half_life_days=half_life_days)
    _write_all(store, specs)
    store.induce_rules()
    return store
# --------------------------------------------------------------------------
# Counterfactual perturbations
# --------------------------------------------------------------------------


def perturb_add_contradiction(specs: List[EpisodeSpec], rng: random.Random) -> List[EpisodeSpec]:
    """Counterfactual: 'what if one more episode, same pattern but the
    opposite outcome, had also happened?' Returns (new_specs, base_spec) so
    the caller can identify exactly which (action, abstracted-pattern) rule
    key was targeted -- perturbation invariants must be checked against that
    specific rule, not every rule in the store (a scenario can contain
    several unrelated patterns; only the targeted one is expected to change)."""
    specs2 = list(specs)
    if not specs2:
        return specs2, None
    base = rng.choice(specs2)
    new_outcome = next(o for o in OUTCOMES if o != base.outcome)
    clone = replace(base, outcome=new_outcome, source="counterfactual",
                     timestamp=base.timestamp + 0.5, episode_id=base.episode_id + "_cf")
    specs2.append(clone)
    return specs2, base


def perturb_shift_time(specs: List[EpisodeSpec], delta_days: float) -> List[EpisodeSpec]:
    """Counterfactual: 'what if all of this had happened earlier/later?'"""
    return [replace(s, timestamp=s.timestamp + delta_days * 86400.0) for s in specs]


def perturb_duplicate(specs: List[EpisodeSpec], rng: random.Random) -> List[EpisodeSpec]:
    """Counterfactual: 'what if the same memory were logged twice?' (should
    be idempotent, not double-counted, if logged with the same episode_id --
    here we use a *different* id to simulate a true duplicate write, which
    legitimately should count as two pieces of evidence)."""
    if not specs:
        return list(specs)
    base = rng.choice(specs)
    dup = replace(base, episode_id=base.episode_id + "_dup")
    return list(specs) + [dup]


def perturb_remove_one(specs: List[EpisodeSpec], rng: random.Random) -> List[EpisodeSpec]:
    """Counterfactual: 'what if one memory had never been written?'"""
    if len(specs) <= 1:
        return list(specs)
    idx = rng.randrange(len(specs))
    return specs[:idx] + specs[idx + 1:]
PERTURBATIONS = ["add_contradiction", "shift_time", "duplicate", "remove_one", "none"]
# --------------------------------------------------------------------------
# Invariants
# --------------------------------------------------------------------------


def invariant_confidence_bounds(store: MemoryGeneralizationStore) -> Tuple[bool, str]:
    for rule in store.rules.values():
        c = rule.base_confidence
        if not (0.0 < c < 1.0):
            return False, f"base_confidence out of (0,1) bounds: {c} for rule {rule.rule_id}"
    return True, "ok"


def invariant_evidence_count_matches(store: MemoryGeneralizationStore) -> Tuple[bool, str]:
    for rule in store.rules.values():
        total_from_provenance = sum(len(v) for v in rule.provenance.values())
        if total_from_provenance != rule.total_evidence:
            return False, (
                f"evidence mismatch for rule {rule.rule_id}: "
                f"provenance total={total_from_provenance} vs total_evidence={rule.total_evidence}"
            )
    return True, "ok"


def invariant_no_sensitive_leak(store: MemoryGeneralizationStore) -> Tuple[bool, str]:
    for ep in store.episodes.values():
        for k in ep.all_sensitive_keys():
            v = ep.context.get(k, "")
            if not (isinstance(v, str) and v.startswith("<REDACTED:")):
                return False, f"sensitive value not redacted in episode {ep.episode_id} key={k!r}"
    for rule in store.rules.values():
        for k, _v in rule.pattern:
            if k in DEFAULT_SENSITIVE_KEYS:
                return False, f"sensitive key {k!r} leaked into rule pattern of {rule.rule_id}"
    return True, "ok"


def invariant_decay_monotonic(store: MemoryGeneralizationStore,
                               offset_days: List[float]) -> Tuple[bool, str]:
    """Check that decayed confidence never *increases* as time moves forward
    from each rule's own last_reinforced moment. Probe times are computed
    relative to each rule (last_reinforced + offset), not as absolute
    timestamps -- otherwise, when episode timestamps are large epoch values,
    small absolute probe times would all fall *before* last_reinforced and
    get clamped to age=0, silently never exercising decay at all."""
    for rule in store.rules.values():
        prev = None
        for off in offset_days:
            t = rule.last_reinforced + off * 86400.0
            c = rule.decayed_confidence(t, store.half_life_days)
            if prev is not None and c > prev + 1e-9:
                return False, f"decayed confidence increased with time for rule {rule.rule_id}"
            prev = c
    return True, "ok"


def invariant_decay_magnitude(store: MemoryGeneralizationStore) -> Tuple[bool, str]:
    """Check decay *magnitude*, not just monotonicity: at exactly one
    half-life past last_reinforced, decayed confidence must be half the base
    confidence (and a quarter at two half-lives), per the documented
    half-life formula. A 'never decays' implementation is monotonic
    (constant) and would pass invariant_decay_monotonic, so monotonicity
    alone cannot catch it -- this magnitude check closes that blind spot."""
    half = store.half_life_days
    if half <= 0:
        return True, "ok"  # decay disabled by configuration; nothing to check
    for rule in store.rules.values():
        for multiples, factor in ((1.0, 0.5), (2.0, 0.25)):
            t = rule.last_reinforced + multiples * half * 86400.0
            expected = rule.base_confidence * factor
            got = rule.decayed_confidence(t, half)
            if abs(got - expected) > max(1e-9, expected * 1e-6):
                return False, (
                    f"decayed confidence magnitude wrong for rule {rule.rule_id} at "
                    f"{multiples:g} half-life(s): expected {expected} "
                    f"(base {rule.base_confidence} x {factor}), got {got}"
                )
    return True, "ok"


def invariant_retrieve_prediction_matches_rule(
    store: MemoryGeneralizationStore,
) -> Tuple[bool, str]:
    """Check the retrieve()/transfer path itself: querying with a rule's own
    abstracted pattern must return that rule as the top exact match, and its
    predicted_outcome must equal the rule's dominant_outcome (with matching
    evidence count and decayed confidence). Without this, a retrieve() that
    flips or garbles predictions passes every rule-state invariant, because
    none of them ever call retrieve()."""
    for rule in store.rules.values():
        if rule.total_evidence < store.min_support or rule.dominant_outcome is None:
            continue
        results = store.retrieve(
            rule.action, dict(rule.pattern), top_k=max(5, len(store.rules))
        )
        if not results:
            return False, f"retrieve returned nothing for rule {rule.rule_id} pattern {dict(rule.pattern)}"
        top = results[0]
        if not top.get("exact_match") or top.get("pattern") != dict(rule.pattern):
            return False, (
                f"retrieve top hit is not the exact-match rule {rule.rule_id}: "
                f"pattern {top.get('pattern')} exact_match={top.get('exact_match')}"
            )
        if top.get("predicted_outcome") != rule.dominant_outcome:
            return False, (
                f"retrieve predicted_outcome {top.get('predicted_outcome')!r} != "
                f"rule dominant_outcome {rule.dominant_outcome!r} for rule {rule.rule_id}"
            )
        if top.get("evidence_count") != rule.total_evidence:
            return False, (
                f"retrieve evidence_count {top.get('evidence_count')} != "
                f"rule total_evidence {rule.total_evidence} for rule {rule.rule_id}"
            )
        expected_conf = rule.decayed_confidence(store.now(), store.half_life_days)
        if abs(top.get("confidence", -1.0) - expected_conf) > 1e-9:
            return False, (
                f"retrieve confidence {top.get('confidence')} != decayed confidence "
                f"{expected_conf} for rule {rule.rule_id}"
            )
    return True, "ok"


def invariant_contradiction_strictly_decreases_confidence(
    baseline: MemoryGeneralizationStore, perturbed: MemoryGeneralizationStore,
    targeted_key: Tuple[str, Any],
) -> Tuple[bool, str]:
    """Counterfactual invariant: adding a *contradicting* episode (same
    pattern, different outcome, no new dominant-outcome evidence) must
    strictly lower the TARGETED rule's base confidence. Under Laplace
    smoothing, (s+1)/(s+c+2) is strictly decreasing in c for any fixed s, so
    this holds universally for the correct implementation -- it is not just
    a non-increase check (which a 'confidence never responds to evidence'
    bug would trivially satisfy). Only the rule matching `targeted_key` is
    checked here: a scenario may contain several unrelated (action,pattern)
    rules, and adding one contradiction only affects the one it targets."""
    rule = baseline.rules.get(targeted_key)
    p_rule = perturbed.rules.get(targeted_key)
    if rule is None or p_rule is None:
        return False, f"targeted rule key {targeted_key} missing from baseline or perturbed store"
    if p_rule.base_confidence >= rule.base_confidence - 1e-9:
        return False, (
            f"confidence did not strictly decrease after adding a contradiction for pattern {targeted_key}: "
            f"{rule.base_confidence} -> {p_rule.base_confidence}"
        )
    return True, "ok"


def invariant_unrelated_rules_unaffected(
    baseline: MemoryGeneralizationStore, perturbed: MemoryGeneralizationStore,
    targeted_key: Tuple[str, Any],
) -> Tuple[bool, str]:
    """Counterfactual invariant (locality): a perturbation that targets one
    specific rule must not change the evidence of any OTHER pre-existing
    rule."""
    for key, rule in baseline.rules.items():
        if key == targeted_key:
            continue
        p_rule = perturbed.rules.get(key)
        if p_rule is None:
            return False, f"unrelated rule pattern {key} disappeared after a localized perturbation"
        if p_rule.outcome_counts != rule.outcome_counts:
            return False, f"unrelated rule pattern {key} changed after a localized perturbation targeting {targeted_key}"
    return True, "ok"


def invariant_evidence_non_decreasing_after_addition(
    baseline: MemoryGeneralizationStore, perturbed: MemoryGeneralizationStore
) -> Tuple[bool, str]:
    """Counterfactual invariant: adding episodes (contradiction/duplicate)
    must never *decrease* total evidence for a pre-existing rule pattern."""
    for key, rule in baseline.rules.items():
        p_rule = perturbed.rules.get(key)
        if p_rule is None:
            return False, f"rule pattern {key} disappeared after addition"
        if p_rule.total_evidence < rule.total_evidence:
            return False, f"evidence decreased for pattern {key} after addition"
    return True, "ok"


def differential_incremental_vs_batch(
    store_cls: Type[MemoryGeneralizationStore], specs: List[EpisodeSpec], clock
) -> Tuple[bool, str]:
    """Differential oracle: batch induction (induce_rules() once on everything)
    must agree exactly with incremental induction (induce_rules([id]) once per
    new episode, in arrival order)."""
    batch_store = build_store(store_cls, specs, clock)
    inc_store = store_cls(clock=clock)
    for spec in specs:
        inc_store.write_episode(
            action=spec.action, context=spec.context, outcome=spec.outcome,
            entity_types=spec.entity_types, source=spec.source,
            sensitive_keys=spec.sensitive_keys, timestamp=spec.timestamp,
            episode_id=spec.episode_id,
        )
        inc_store.induce_rules([spec.episode_id])
    if set(batch_store.rules.keys()) != set(inc_store.rules.keys()):
        return False, "incremental vs batch: rule key sets differ"
    for key in batch_store.rules:
        b, i = batch_store.rules[key], inc_store.rules[key]
        if b.outcome_counts != i.outcome_counts:
            return False, (
                f"incremental vs batch outcome_counts differ for {key}: "
                f"{b.outcome_counts} vs {i.outcome_counts}"
            )
    return True, "ok"
# --------------------------------------------------------------------------
# Case execution & structured report
# --------------------------------------------------------------------------

@dataclass


class Violation:
    invariant: str
    detail: str
    case_id: str

@dataclass


class CaseReport:
    case_id: str
    perturbation: str
    n_episodes: int
    passed: bool
    violations: List[Violation] = field(default_factory=list)
# Day-offsets (from each rule's own last_reinforced) used to probe decay.
_DECAY_PROBE_OFFSET_DAYS = [0.0, 10.0, 60.0, 365.0]


def run_case(
    store_cls: Type[MemoryGeneralizationStore],
    specs: List[EpisodeSpec],
    perturbation_kind: str,
    rng: random.Random,
    case_id: Optional[str] = None,
) -> CaseReport:
    """Run all invariant checks (single-state + counterfactual + differential
    oracle) for one scenario and one chosen perturbation kind."""
    case_id = case_id or f"{perturbation_kind}_{rng.randint(0, 10**9)}"
    clock = lambda: 0.0  # fixed clock: decay is probed explicitly via _DECAY_PROBE_OFFSET_DAYS
    violations: List[Violation] = []
    baseline = build_store(store_cls, specs, clock)
    for name, fn in (
        ("confidence_bounds", lambda: invariant_confidence_bounds(baseline)),
        ("evidence_count_matches", lambda: invariant_evidence_count_matches(baseline)),
        ("no_sensitive_leak", lambda: invariant_no_sensitive_leak(baseline)),
        ("decay_monotonic", lambda: invariant_decay_monotonic(baseline, _DECAY_PROBE_OFFSET_DAYS)),
        ("decay_magnitude", lambda: invariant_decay_magnitude(baseline)),
        ("retrieve_prediction_matches_rule", lambda: invariant_retrieve_prediction_matches_rule(baseline)),
    ):
        ok, msg = fn()
        if not ok:
            violations.append(Violation(name, msg, case_id))
    ok, msg = differential_incremental_vs_batch(store_cls, specs, clock)
    if not ok:
        violations.append(Violation("differential_incremental_vs_batch", msg, case_id))
    if perturbation_kind != "none":
        if perturbation_kind == "add_contradiction":
            pspecs, targeted_base = perturb_add_contradiction(specs, rng)
        elif perturbation_kind == "shift_time":
            pspecs = perturb_shift_time(specs, delta_days=rng.uniform(1, 30))
        elif perturbation_kind == "duplicate":
            pspecs = perturb_duplicate(specs, rng)
        elif perturbation_kind == "remove_one":
            pspecs = perturb_remove_one(specs, rng)
        else:
            raise ValueError(f"unknown perturbation kind {perturbation_kind!r}")
        perturbed = build_store(store_cls, pspecs, clock)
        for name, fn in (
            ("no_sensitive_leak_perturbed", lambda: invariant_no_sensitive_leak(perturbed)),
            ("confidence_bounds_perturbed", lambda: invariant_confidence_bounds(perturbed)),
        ):
            ok, msg = fn()
            if not ok:
                violations.append(Violation(name, msg, case_id))
        if perturbation_kind == "add_contradiction":
            if targeted_base is not None:
                sensitive = set(targeted_base.sensitive_keys) | (set(targeted_base.context) & DEFAULT_SENSITIVE_KEYS)
                targeted_key = compute_signature(
                    targeted_base.action, targeted_base.context, targeted_base.entity_types, sensitive
                )
                ok, msg = invariant_contradiction_strictly_decreases_confidence(baseline, perturbed, targeted_key)
                if not ok:
                    violations.append(Violation("contradiction_strictly_decreases", msg, case_id))
                ok, msg = invariant_unrelated_rules_unaffected(baseline, perturbed, targeted_key)
                if not ok:
                    violations.append(Violation("unrelated_rules_unaffected", msg, case_id))
            ok, msg = invariant_evidence_non_decreasing_after_addition(baseline, perturbed)
            if not ok:
                violations.append(Violation("evidence_non_decreasing", msg, case_id))
        if perturbation_kind == "duplicate":
            ok, msg = invariant_evidence_non_decreasing_after_addition(baseline, perturbed)
            if not ok:
                violations.append(Violation("evidence_non_decreasing", msg, case_id))
    return CaseReport(
        case_id=case_id, perturbation=perturbation_kind, n_episodes=len(specs),
        passed=(len(violations) == 0), violations=violations,
    )
# --------------------------------------------------------------------------
# Counterexample minimization (simplified ddmin over the episode list)
# --------------------------------------------------------------------------


def minimize_counterexample(
    store_cls: Type[MemoryGeneralizationStore],
    specs: List[EpisodeSpec],
    perturbation_kind: str,
    invariant_name: str,
    seed: int = 0,
) -> List[EpisodeSpec]:
    """Given a scenario that is known to trigger `invariant_name` under
    `perturbation_kind`, return a smaller scenario that still triggers it
    (greedy 1-minimal ddmin: repeatedly drop one episode at a time as long as
    the violation still reproduces)."""

    def fails(candidate: List[EpisodeSpec]) -> bool:
        if not candidate:
            return False
        report = run_case(store_cls, candidate, perturbation_kind, random.Random(seed))
        return any(v.invariant == invariant_name for v in report.violations)
    current = list(specs)
    if not fails(current):
        return current  # nothing to minimize -- does not reproduce as given
    changed = True
    while changed and len(current) > 1:
        changed = False
        for i in range(len(current)):
            candidate = current[:i] + current[i + 1:]
            if fails(candidate):
                current = candidate
                changed = True
                break
    return current
# --------------------------------------------------------------------------
# Top-level driver
# --------------------------------------------------------------------------


def run_verification_suite(
    seed: int,
    n_cases: int = 20,
    store_cls: Type[MemoryGeneralizationStore] = MemoryGeneralizationStore,
    n_episodes_range: Tuple[int, int] = (2, 6),
) -> Tuple[Dict[str, Any], List[CaseReport]]:
    """Generate `n_cases` deterministic (seeded) scenarios, run every
    perturbation+invariant check on each, and return (summary, reports). Any
    exception raised while building/running a case is caught and reported as
    an 'exception' violation rather than propagating -- the suite as a whole
    never crashes because one case's input was malformed or the SUT raised."""
    rng = random.Random(seed)
    reports: List[CaseReport] = []
    for i in range(n_cases):
        n_eps = rng.randint(*n_episodes_range)
        kind = rng.choice(PERTURBATIONS)
        case_id = f"case{i}_{kind}"
        try:
            specs = gen_scenario(rng, n_eps)
            report = run_case(store_cls, specs, kind, rng, case_id=case_id)
        except Exception as exc:  # noqa: BLE001 -- intentional: isolate SUT/generator failures
            report = CaseReport(
                case_id=case_id, perturbation=kind, n_episodes=n_eps, passed=False,
                violations=[Violation("exception", f"{type(exc).__name__}: {exc}", case_id)],
            )
        reports.append(report)
    failed = [r for r in reports if not r.passed]
    invariant_failure_counts: Dict[str, int] = {}
    for r in failed:
        for v in r.violations:
            invariant_failure_counts[v.invariant] = invariant_failure_counts.get(v.invariant, 0) + 1
    summary = {
        "seed": seed,
        "total_cases": len(reports),
        "passed_cases": len(reports) - len(failed),
        "failed_cases": len(failed),
        "invariant_failure_counts": invariant_failure_counts,
    }
    return summary, reports
# --------------------------------------------------------------------------
# Deliberately-injected defects in the SUT, used ONLY to validate that this
# verifier can catch real defects (see test_verifier.py).
# --------------------------------------------------------------------------


class BuggySemanticRuleBadConfidence(SemanticRule):
    """Injected defect #1: confidence formula ignores contradicting evidence
    entirely, so it never drops when counterevidence accumulates."""

    @property

    def base_confidence(self) -> float:  # type: ignore[override]
        s = self.supports
        return 0.999 if s > 0 else 0.001


class MutantStoreBadConfidence(MemoryGeneralizationStore):
    rule_cls = BuggySemanticRuleBadConfidence


class BuggySemanticRuleBadDecay(SemanticRule):
    """Injected defect #2: decay exponent sign is flipped, so confidence
    *increases* with age instead of decreasing."""

    def decayed_confidence(self, now: float, half_life_days: float = 30.0) -> float:  # type: ignore[override]
        if half_life_days <= 0:
            return self.base_confidence
        age_days = max(0.0, (now - self.last_reinforced) / 86400.0)
        decay = 0.5 ** (-age_days / half_life_days)  # BUG: should be +age_days
        return self.base_confidence * decay


class MutantStoreBadDecay(MemoryGeneralizationStore):
    rule_cls = BuggySemanticRuleBadDecay


class MutantStoreSensitiveLeak(MemoryGeneralizationStore):
    """Injected defect #3: after the (correct) redaction step, the raw
    context is merged back in, leaking sensitive values into the episode."""

    def write_episode(self, *args, **kwargs):  # type: ignore[override]
        ep = super().write_episode(*args, **kwargs)
        raw_context = kwargs.get("context")
        if raw_context is None and len(args) > 1:
            raw_context = args[1]
        ep.context.update(raw_context or {})
        return ep


class MutantStoreEvidenceMismatch(MemoryGeneralizationStore):
    """Injected defect #4: provenance lists get duplicated without updating
    outcome_counts, breaking the evidence/provenance consistency invariant."""

    def induce_rules(self, episode_ids=None):  # type: ignore[override]
        rules = super().induce_rules(episode_ids)
        for rule in rules.values():
            for outcome in list(rule.provenance.keys()):
                rule.provenance[outcome] = rule.provenance[outcome] + rule.provenance[outcome]
        return rules


class BuggySemanticRuleNoDecay(SemanticRule):
    """Injected defect #5: confidence never decays (constant over time).
    Monotonic, so only the decay-magnitude invariant can catch it."""

    def decayed_confidence(self, now: float, half_life_days: float = 30.0) -> float:  # type: ignore[override]
        return self.base_confidence


class MutantStoreNoDecay(MemoryGeneralizationStore):
    rule_cls = BuggySemanticRuleNoDecay


class MutantStoreRetrieveFlip(MemoryGeneralizationStore):
    """Injected defect #6: retrieve() flips every predicted outcome while
    rule state stays correct -- only an invariant that actually calls
    retrieve() and compares against the rule can catch it."""

    def retrieve(self, *args, **kwargs):  # type: ignore[override]
        results = super().retrieve(*args, **kwargs)
        for r in results:
            r["predicted_outcome"] = "deny" if r["predicted_outcome"] == "allow" else "allow"
        return results


class ExplodingStore(MemoryGeneralizationStore):
    """Used only to test the verifier's own exception handling: every write
    raises, simulating a totally broken SUT."""

    def write_episode(self, *args, **kwargs):  # type: ignore[override]
        raise RuntimeError("simulated catastrophic failure in write_episode")
