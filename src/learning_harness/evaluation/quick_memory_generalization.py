"""
memory_generalization.py
=========================
A minimal but complete "episodic -> semantic" memory generalization module.
Design summary
---------------
- `Episode`: one concrete, timestamped experience (action + context + outcome +
  provenance). Sensitive fields are redacted (hashed) the moment the episode is
  written, so raw PII never lives in the store.
- `SemanticRule`: a generalized pattern induced from >=1 episodes that share the
  same *abstracted* signature (action + abstracted conditions). It tracks
  per-outcome evidence counts, so confidence, contradiction handling, and the
  "dominant outcome" are all derived quantities, not separately-maintained
  counters that could drift out of sync.
- `MemoryGeneralizationStore`: orchestrates writing episodes, inducing rules
  (batch or incremental -- both converge to the same state, see
  `verifier.differential_incremental_vs_batch`), and retrieving/transferring
  rules to unseen tasks via similarity over abstracted conditions.
Key algorithmic choices
------------------------
1. Abstraction: a caller-supplied `entity_types` dict says which context keys
   hold *entity* values (e.g. {"user": "PERSON"}). Those values are replaced by
   a type placeholder "<PERSON>" when computing a rule's signature, which is
   what "abstracts away specific entities". Keys not listed are treated as
   literal categorical conditions (e.g. day_of_week="Mon") and kept as-is.
   This is deliberately simple/deterministic (no NLP/NER) -- see Limitations.
2. Confidence & evidence: a rule stores `outcome_counts: {outcome: count}`.
   `dominant_outcome` = argmax outcome. `supports` = count for the dominant
   outcome, `contradicts` = everything else. Confidence uses Laplace smoothing:
       confidence = (supports + 1) / (supports + contradicts + 2)
   so confidence is always in (0, 1), degrades gracefully with little evidence,
   and *provably* cannot rise when contradicting evidence is added without also
   adding dominant-outcome evidence (checked by the verifier in part 2).
3. Conflict handling: contradicting episodes are not rejected -- they're folded
   into `outcome_counts` under their own outcome key. If contradicting evidence
   later outnumbers the original dominant outcome, `dominant_outcome` flips
   automatically (no special-case code needed) and confidence reflects the new
   majority support.
4. Time decay: confidence decays with a half-life (default 30 days) measured
   from the rule's most recent reinforcing episode (`last_reinforced`), i.e.
   actively-used/reinforced rules stay confident; stale ones fade:
       decayed_confidence = base_confidence * 0.5 ** (age_days / half_life_days)
5. Source traceability: every supporting/contradicting episode id is kept in
   `rule.provenance[outcome]`, so any rule can be traced back to the concrete
   episodes (and their `source` field) that produced it.
6. Sensitive fields: any context key in `DEFAULT_SENSITIVE_KEYS` or explicitly
   flagged via `sensitive_keys=` is (a) redacted to an irreversible hash token
   in the stored episode itself (`Episode.redacted_context`), and (b) excluded
   *entirely* from the abstracted signature used to induce/match rules -- i.e.
   sensitive fields can never become part of a generalized rule's condition,
   which is the stronger of the two options the task allows ("
■■■■■■■
").
7. Retrieval/transfer to unseen tasks: `retrieve()` abstracts the *query*
   context the same way, then ranks known rules by Jaccard similarity of their
   abstracted condition sets (exact matches first), returning decayed
   confidence + provenance for each candidate. This lets a rule learned from
   entity A transfer to a novel entity B with the same abstracted shape.
Boundary conditions & known failure modes
------------------------------------------
- Context values must be hashable scalars (str/int/float/bool/None/tuple) --
  unhashable values (e.g. a list) will raise a TypeError when building the
  frozenset signature. This is a deliberate simplicity/safety trade-off.
- Entity abstraction is caller-declared, not auto-detected: if the caller
  forgets to mark a key as an entity type, the raw literal value is used and
  generalization across different entities for that key will not happen.
- `DEFAULT_SENSITIVE_KEYS` is a static allow-list; secrets under unexpected key
  names are not auto-redacted unless the caller also passes `sensitive_keys=`.
  This module does not scan string *values* for PII patterns (e.g. it will not
  notice an email address stored under a key named "note").
- Rule induction/confidence are purely count-based majority statistics; there
  is no causal reasoning, so spurious correlations in the training episodes
  will generalize just as confidently as real ones until contradicted.
- Concept drift is only handled via time decay, not detected; a rule can decay
  to low confidence while never being told "the world changed".
- Everything is in-memory; there is no persistence layer (by design, to keep
  the module stdlib-only and dependency-free). A caller wanting durability can
  serialize `store.episodes`/`store.rules` with `dataclasses.asdict` + `json`.
- Hash-based redaction is one-way but not cryptographically secured against a
  small-domain brute force (e.g. guessing an email address and checking the
  hash); it is meant to prevent *accidental* leakage into rules/logs, not to
  withstand a determined adversary with store access.
"""
import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple
REDACTED_PREFIX = "<REDACTED:"
# Context keys that are *always* treated as sensitive, regardless of caller
# input, and therefore redacted on write and excluded from every generalized
# rule signature.
DEFAULT_SENSITIVE_KEYS: Set[str] = {
    "ssn", "password", "credit_card", "email", "phone", "address", "token", "api_key",
}


def _redact_value(key: str, value: Any) -> str:
    """One-way, deterministic redaction: same raw value -> same token (so
    equality-based matching still works) but the raw value is not recoverable
    from the token alone."""
    digest = hashlib.sha256(repr(value).encode("utf-8")).hexdigest()[:12]
    return f"{REDACTED_PREFIX}{key}:{digest}>"


def _is_hashable(value: Any) -> bool:
    try:
        hash(value)
        return True
    except TypeError:
        return False

@dataclass


class Episode:
    """One concrete, timestamped experience."""
    episode_id: str
    timestamp: float
    action: str
    context: Dict[str, Any]
    entity_types: Dict[str, str] = field(default_factory=dict)
    outcome: str = ""
    source: str = "unknown"
    sensitive_keys: Set[str] = field(default_factory=set)

    def all_sensitive_keys(self) -> Set[str]:
        return set(self.sensitive_keys) | (set(self.context) & DEFAULT_SENSITIVE_KEYS)

    def redacted_context(self) -> Dict[str, Any]:
        """Return a copy of context with every sensitive key's value replaced
        by an irreversible redaction token."""
        sensitive = self.all_sensitive_keys()
        out: Dict[str, Any] = {}
        for k, v in self.context.items():
            out[k] = _redact_value(k, v) if k in sensitive else v
        return out


def abstract_condition(key: str, value: Any, entity_types: Dict[str, str]) -> Tuple[str, Any]:
    """Abstract a single context key/value pair: entity-typed keys collapse to
    a type placeholder; everything else is kept literal."""
    if key in entity_types:
        return (key, f"<{entity_types[key]}>")
    return (key, value)


def compute_signature(
    action: str,
    context: Dict[str, Any],
    entity_types: Dict[str, str],
    sensitive_keys: Set[str],
) -> Tuple[str, FrozenSet[Tuple[str, Any]]]:
    """Compute the abstracted (action, condition-set) signature used to group
    episodes into semantic rules. Sensitive keys are dropped entirely -- they
    never participate in a generalized pattern."""
    conditions = []
    for k, v in context.items():
        if k in sensitive_keys:
            continue
        if not _is_hashable(v):
            raise TypeError(
                f"context value for key {k!r} is not hashable ({type(v).__name__}); "
                "memory_generalization only supports hashable scalar context values"
            )
        conditions.append(abstract_condition(k, v, entity_types))
    return action, frozenset(conditions)

@dataclass


class SemanticRule:
    """A generalized pattern induced from one or more episodes sharing the
    same abstracted signature."""
    rule_id: str
    action: str
    pattern: FrozenSet[Tuple[str, Any]]
    outcome_counts: Dict[str, int] = field(default_factory=dict)
    first_seen: float = 0.0
    last_reinforced: float = 0.0
    # outcome -> list of supporting/contradicting episode ids (source traceability)
    provenance: Dict[str, List[str]] = field(default_factory=dict)

    @property

    def total_evidence(self) -> int:
        return sum(self.outcome_counts.values())

    @property

    def dominant_outcome(self) -> Optional[str]:
        if not self.outcome_counts:
            return None
        # tie-break deterministically by outcome label so results are
        # reproducible given the same evidence.
        return max(self.outcome_counts.items(), key=lambda kv: (kv[1], kv[0]))[0]

    @property

    def supports(self) -> int:
        d = self.dominant_outcome
        return self.outcome_counts.get(d, 0) if d is not None else 0

    @property

    def contradicts(self) -> int:
        return self.total_evidence - self.supports

    @property

    def base_confidence(self) -> float:
        s, c = self.supports, self.contradicts
        # Laplace-smoothed confidence: always in (0, 1), never exactly 0 or 1.
        return (s + 1) / (s + c + 2)

    def decayed_confidence(self, now: float, half_life_days: float = 30.0) -> float:
        if half_life_days <= 0:
            return self.base_confidence
        age_days = max(0.0, (now - self.last_reinforced) / 86400.0)
        decay = 0.5 ** (age_days / half_life_days)
        return self.base_confidence * decay


class MemoryGeneralizationStore:
    """Episodic memory store + semantic rule induction/retrieval engine."""
    # Overridable in subclasses to inject an alternate SemanticRule
    # implementation (used by the verifier's mutants in part 2).
    rule_cls = SemanticRule

    def __init__(
        self,
        clock=None,
        min_support: int = 1,
        half_life_days: float = 30.0,
        sensitive_keys: Optional[Set[str]] = None,
    ):
        self.episodes: Dict[str, Episode] = {}
        self.rules: Dict[Tuple[str, FrozenSet[Tuple[str, Any]]], SemanticRule] = {}
        self._clock = clock or time.time
        self.min_support = min_support
        self.half_life_days = half_life_days
        self.extra_sensitive_keys: Set[str] = set(sensitive_keys or set())

    def now(self) -> float:
        return self._clock()
    # ---------------------------------------------------------------- write

    def write_episode(
        self,
        action: str,
        context: Dict[str, Any],
        outcome: str,
        entity_types: Optional[Dict[str, str]] = None,
        source: str = "unknown",
        sensitive_keys: Optional[Set[str]] = None,
        timestamp: Optional[float] = None,
        episode_id: Optional[str] = None,
    ) -> Episode:
        if not isinstance(context, dict):
            raise TypeError("context must be a dict")
        if not action or not isinstance(action, str):
            raise ValueError("action must be a non-empty string")
        if outcome is None or not isinstance(outcome, str):
            raise ValueError("outcome must be a string")
        ep = Episode(
            episode_id=episode_id or str(uuid.uuid4()),
            timestamp=timestamp if timestamp is not None else self.now(),
            action=action,
            context=dict(context),
            entity_types=dict(entity_types or {}),
            outcome=outcome,
            source=source,
            sensitive_keys=set(sensitive_keys or set()) | self.extra_sensitive_keys,
        )
        # Redact immediately: raw sensitive values never persist in the store.
        ep.context = ep.redacted_context()
        self.episodes[ep.episode_id] = ep
        return ep
    # -------------------------------------------------------------- induce

    def induce_rules(self, episode_ids: Optional[List[str]] = None):
        """(Re)build semantic rules by grouping episodes by abstracted
        signature. Can be called in batch (episode_ids=None -> all episodes)
        or incrementally (pass only the new ids). Idempotent: re-processing an
        episode id that has already been incorporated into its rule is a
        no-op, so calling this repeatedly on overlapping id sets is safe."""
        ids = episode_ids if episode_ids is not None else list(self.episodes.keys())
        for eid in ids:
            ep = self.episodes.get(eid)
            if ep is None:
                raise KeyError(f"unknown episode_id {eid!r}")
            sig_action, sig_pattern = compute_signature(
                ep.action, ep.context, ep.entity_types, ep.all_sensitive_keys()
            )
            key = (sig_action, sig_pattern)
            rule = self.rules.get(key)
            if rule is None:
                rule = self.rule_cls(
                    rule_id=str(uuid.uuid4()),
                    action=sig_action,
                    pattern=sig_pattern,
                    first_seen=ep.timestamp,
                    last_reinforced=ep.timestamp,
                )
                self.rules[key] = rule
            already_incorporated = any(eid in lst for lst in rule.provenance.values())
            if already_incorporated:
                continue
            rule.outcome_counts[ep.outcome] = rule.outcome_counts.get(ep.outcome, 0) + 1
            rule.provenance.setdefault(ep.outcome, []).append(eid)
            rule.last_reinforced = max(rule.last_reinforced, ep.timestamp)
            rule.first_seen = min(rule.first_seen, ep.timestamp)
        return self.rules
    # ------------------------------------------------------------- retrieve

    def retrieve(
        self,
        action: str,
        context: Dict[str, Any],
        entity_types: Optional[Dict[str, str]] = None,
        sensitive_keys: Optional[Set[str]] = None,
        top_k: int = 5,
        min_confidence: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """Retrieve and rank rules relevant to a (possibly unseen) task,
        abstracting the query context the same way episodes are abstracted,
        and ranking candidates by Jaccard similarity of abstracted conditions
        (exact signature matches first). This is the transfer-to-unseen-task
        path: a rule learned from entity A can match a query about entity B
        if both abstract to the same pattern."""
        if not isinstance(context, dict):
            raise TypeError("context must be a dict")
        entity_types = entity_types or {}
        sensitive = set(sensitive_keys or set()) | self.extra_sensitive_keys | (
            set(context) & DEFAULT_SENSITIVE_KEYS
        )
        _, query_pattern = compute_signature(action, context, entity_types, sensitive)
        now = self.now()
        results = []
        for (r_action, r_pattern), rule in self.rules.items():
            if r_action != action:
                continue
            if rule.total_evidence < self.min_support:
                continue
            overlap = query_pattern & r_pattern
            union = query_pattern | r_pattern
            similarity = (len(overlap) / len(union)) if union else 0.0
            exact = query_pattern == r_pattern
            if similarity <= 0 and not exact:
                continue
            conf = rule.decayed_confidence(now, self.half_life_days)
            if conf < min_confidence:
                continue
            results.append(
                {
                    "rule_id": rule.rule_id,
                    "action": rule.action,
                    "pattern": dict(rule.pattern),
                    "predicted_outcome": rule.dominant_outcome,
                    "confidence": conf,
                    "base_confidence": rule.base_confidence,
                    "evidence_count": rule.total_evidence,
                    "similarity": similarity,
                    "exact_match": exact,
                    "provenance": {o: list(ids) for o, ids in rule.provenance.items()},
                }
            )
        results.sort(key=lambda r: (r["exact_match"], r["similarity"], r["confidence"]), reverse=True)
        return results[:top_k]
