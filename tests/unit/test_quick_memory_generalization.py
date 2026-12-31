"""
test_memory_generalization.py
================================
unittest coverage for memory_generalization.py, covering exactly the
required scenarios: normal generalization, counterexample lowers confidence,
conflict, decay, transfer to unseen tasks, redaction, empty input/exceptions
-- plus an idempotency check.
Run with:
    python3 -m unittest test_memory_generalization -v
"""
import unittest
from learning_harness.evaluation.quick_memory_generalization import (
    DEFAULT_SENSITIVE_KEYS,
    Episode,
    MemoryGeneralizationStore,
    SemanticRule,
    abstract_condition,
    compute_signature,
)


def make_store(now=0.0, half_life_days=30.0, min_support=1):
    box = {"t": now}
    store = MemoryGeneralizationStore(clock=lambda: box["t"], half_life_days=half_life_days,
                                       min_support=min_support)
    return store, box


class TestNormalGeneralization(unittest.TestCase):

    def test_rule_induced_from_multiple_episodes_with_same_pattern(self):
        store, _ = make_store()
        for i, user in enumerate(["alice", "bob", "carol"]):
            store.write_episode(
                action="approve_request",
                context={"user": user, "day_of_week": "Mon"},
                outcome="allow",
                entity_types={"user": "PERSON"},
                source=f"log_{i}",
                timestamp=float(i),
                episode_id=f"ep{i}",
            )
        rules = store.induce_rules()
        self.assertEqual(len(rules), 1)
        rule = next(iter(rules.values()))
        self.assertEqual(rule.dominant_outcome, "allow")
        self.assertEqual(rule.supports, 3)
        self.assertEqual(rule.contradicts, 0)
        self.assertAlmostEqual(rule.base_confidence, 4 / 5)
        # abstraction: the three different concrete users collapsed to one pattern
        self.assertIn(("user", "<PERSON>"), rule.pattern)
        self.assertIn(("day_of_week", "Mon"), rule.pattern)

    def test_abstract_condition_entity_vs_literal(self):
        self.assertEqual(abstract_condition("user", "alice", {"user": "PERSON"}), ("user", "<PERSON>"))
        self.assertEqual(abstract_condition("day_of_week", "Mon", {"user": "PERSON"}), ("day_of_week", "Mon"))


class TestCounterexampleLowersConfidence(unittest.TestCase):

    def test_single_contradiction_lowers_confidence(self):
        store, _ = make_store()
        for i in range(4):
            store.write_episode(
                action="flag_transaction", context={"merchant": f"m{i}", "risk_level": "high"},
                outcome="deny", entity_types={"merchant": "ORG"}, timestamp=float(i), episode_id=f"ep{i}",
            )
        store.induce_rules()
        rule = next(iter(store.rules.values()))
        conf_before = rule.base_confidence
        self.assertAlmostEqual(conf_before, 5 / 6)  # (4+1)/(4+0+2)
        store.write_episode(
            action="flag_transaction", context={"merchant": "m99", "risk_level": "high"},
            outcome="allow", entity_types={"merchant": "ORG"}, timestamp=10.0, episode_id="ep_contra",
        )
        store.induce_rules(["ep_contra"])
        rule_after = next(iter(store.rules.values()))
        self.assertLess(rule_after.base_confidence, conf_before)
        self.assertEqual(rule_after.contradicts, 1)
        self.assertEqual(rule_after.dominant_outcome, "deny")  # still a minority contradiction


class TestConflict(unittest.TestCase):

    def test_enough_contradictions_flip_dominant_outcome(self):
        store, _ = make_store()
        eid = 0
        for _ in range(2):
            store.write_episode(action="recommend_item", context={"item": "x", "risk_level": "low"},
                                 outcome="allow", entity_types={"item": "PRODUCT"},
                                 timestamp=float(eid), episode_id=f"ep{eid}")
            eid += 1
        for _ in range(5):
            store.write_episode(action="recommend_item", context={"item": "y", "risk_level": "low"},
                                 outcome="deny", entity_types={"item": "PRODUCT"},
                                 timestamp=float(eid), episode_id=f"ep{eid}")
            eid += 1
        store.induce_rules()
        rule = next(iter(store.rules.values()))
        self.assertEqual(rule.dominant_outcome, "deny")  # majority flipped
        self.assertEqual(rule.supports, 5)
        self.assertEqual(rule.contradicts, 2)
        self.assertEqual(rule.total_evidence, 7)

    def test_induce_rules_raises_on_unknown_episode_id(self):
        store, _ = make_store()
        with self.assertRaises(KeyError):
            store.induce_rules(["does_not_exist"])

    def test_idempotent_reinduction_does_not_double_count(self):
        store, _ = make_store()
        store.write_episode(action="approve_request", context={"user": "a", "day_of_week": "Mon"},
                             outcome="allow", entity_types={"user": "PERSON"}, timestamp=0.0, episode_id="e1")
        store.induce_rules()
        store.induce_rules()  # re-run on the same full set
        store.induce_rules(["e1"])  # re-run on the same single id
        rule = next(iter(store.rules.values()))
        self.assertEqual(rule.total_evidence, 1)


class TestTimeDecay(unittest.TestCase):

    def test_confidence_decays_with_age_and_is_monotonic(self):
        store, box = make_store(now=0.0, half_life_days=10.0)
        store.write_episode(action="approve_request", context={"user": "a", "day_of_week": "Mon"},
                             outcome="allow", entity_types={"user": "PERSON"},
                             timestamp=0.0, episode_id="e1")
        store.induce_rules()
        rule = next(iter(store.rules.values()))
        base = rule.base_confidence
        c0 = rule.decayed_confidence(0.0, store.half_life_days)
        c_half_life = rule.decayed_confidence(10 * 86400.0, store.half_life_days)
        c_far = rule.decayed_confidence(365 * 86400.0, store.half_life_days)
        self.assertAlmostEqual(c0, base)
        self.assertAlmostEqual(c_half_life, base / 2, places=6)
        self.assertLess(c_far, c_half_life)
        self.assertLess(c_half_life, c0)
        self.assertGreaterEqual(c_far, 0.0)

    def test_zero_half_life_disables_decay(self):
        store, _ = make_store(half_life_days=0.0)
        store.write_episode(action="approve_request", context={"user": "a"}, outcome="allow",
                             entity_types={"user": "PERSON"}, timestamp=0.0, episode_id="e1")
        store.induce_rules()
        rule = next(iter(store.rules.values()))
        self.assertEqual(rule.decayed_confidence(99999.0, 0.0), rule.base_confidence)


class TestTransferToUnseenTask(unittest.TestCase):

    def test_rule_learned_on_one_entity_transfers_to_a_new_unseen_entity(self):
        store, _ = make_store()
        for i, user in enumerate(["alice", "bob", "carol", "dave"]):
            store.write_episode(action="approve_request", context={"user": user, "day_of_week": "Fri"},
                                 outcome="allow", entity_types={"user": "PERSON"},
                                 timestamp=float(i), episode_id=f"ep{i}")
        store.induce_rules()
        # "zoe" was never seen during training -- this is the unseen task.
        results = store.retrieve(action="approve_request", context={"user": "zoe", "day_of_week": "Fri"},
                                  entity_types={"user": "PERSON"})
        self.assertTrue(len(results) >= 1)
        top = results[0]
        self.assertTrue(top["exact_match"])
        self.assertEqual(top["predicted_outcome"], "allow")
        self.assertGreater(top["confidence"], 0.5)
        self.assertEqual(top["evidence_count"], 4)

    def test_partial_match_ranked_below_exact_match(self):
        store, _ = make_store()
        store.write_episode(action="approve_request", context={"user": "a", "day_of_week": "Fri"},
                             outcome="allow", entity_types={"user": "PERSON"}, timestamp=0.0, episode_id="e1")
        store.write_episode(action="approve_request", context={"user": "b", "day_of_week": "Fri"},
                             outcome="allow", entity_types={"user": "PERSON"}, timestamp=1.0, episode_id="e2")
        store.induce_rules()
        # Query differs in day_of_week -> partial (non-exact) match only.
        results = store.retrieve(action="approve_request", context={"user": "c", "day_of_week": "Sat"},
                                  entity_types={"user": "PERSON"})
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["exact_match"])
        self.assertGreater(results[0]["similarity"], 0.0)

    def test_retrieve_on_empty_store_returns_empty_list(self):
        store, _ = make_store()
        self.assertEqual(store.retrieve(action="approve_request", context={"user": "a"}), [])


class TestRedaction(unittest.TestCase):

    def test_default_sensitive_key_is_redacted_on_write(self):
        store, _ = make_store()
        ep = store.write_episode(action="approve_request",
                                  context={"user": "alice", "email": "alice@example.com"},
                                  outcome="allow", entity_types={"user": "PERSON"},
                                  timestamp=0.0, episode_id="e1")
        self.assertTrue(ep.context["email"].startswith("<REDACTED:"))
        self.assertNotIn("alice@example.com", ep.context["email"])
        self.assertEqual(ep.context["user"], "alice")  # non-sensitive field untouched

    def test_custom_sensitive_key_is_also_redacted(self):
        store, _ = make_store()
        ep = store.write_episode(action="approve_request",
                                  context={"user": "alice", "internal_note": "secret-123"},
                                  outcome="allow", entity_types={"user": "PERSON"},
                                  sensitive_keys={"internal_note"}, timestamp=0.0, episode_id="e1")
        self.assertTrue(ep.context["internal_note"].startswith("<REDACTED:"))

    def test_sensitive_fields_are_excluded_from_rule_pattern_entirely(self):
        store, _ = make_store()
        for i, user in enumerate(["alice", "bob"]):
            store.write_episode(action="approve_request",
                                 context={"user": user, "email": f"{user}@example.com", "day_of_week": "Mon"},
                                 outcome="allow", entity_types={"user": "PERSON"},
                                 timestamp=float(i), episode_id=f"e{i}")
        store.induce_rules()
        rule = next(iter(store.rules.values()))
        pattern_keys = {k for k, _ in rule.pattern}
        self.assertNotIn("email", pattern_keys)
        for k, v in rule.pattern:
            self.assertFalse(isinstance(v, str) and "@example.com" in v)

    def test_redaction_is_deterministic_for_equal_values(self):
        store, _ = make_store()
        ep1 = store.write_episode(action="a", context={"email": "x@example.com"}, outcome="o",
                                   timestamp=0.0, episode_id="e1")
        ep2 = store.write_episode(action="a", context={"email": "x@example.com"}, outcome="o",
                                   timestamp=1.0, episode_id="e2")
        self.assertEqual(ep1.context["email"], ep2.context["email"])


class TestEmptyInputAndExceptions(unittest.TestCase):

    def test_write_episode_rejects_non_dict_context(self):
        store, _ = make_store()
        with self.assertRaises(TypeError):
            store.write_episode(action="a", context="not-a-dict", outcome="o")

    def test_write_episode_rejects_empty_action(self):
        store, _ = make_store()
        with self.assertRaises(ValueError):
            store.write_episode(action="", context={}, outcome="o")

    def test_write_episode_rejects_non_string_outcome(self):
        store, _ = make_store()
        with self.assertRaises(ValueError):
            store.write_episode(action="a", context={}, outcome=None)

    def test_write_episode_accepts_empty_context(self):
        store, _ = make_store()
        ep = store.write_episode(action="a", context={}, outcome="o", timestamp=0.0, episode_id="e1")
        self.assertEqual(ep.context, {})

    def test_induce_rules_on_empty_store_returns_empty_dict(self):
        store, _ = make_store()
        self.assertEqual(store.induce_rules(), {})

    def test_retrieve_rejects_non_dict_context(self):
        store, _ = make_store()
        with self.assertRaises(TypeError):
            store.retrieve(action="a", context="nope")

    def test_unhashable_context_value_raises_on_induce(self):
        store, _ = make_store()
        store.write_episode(action="a", context={"tags": ["x", "y"]}, outcome="o",
                             timestamp=0.0, episode_id="e1")
        with self.assertRaises(TypeError):
            store.induce_rules()
if __name__ == "__main__":
    unittest.main(verbosity=2)
