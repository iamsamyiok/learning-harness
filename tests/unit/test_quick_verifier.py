"""
test_verifier.py
==================
unittest coverage for verifier.py, covering exactly the required scenarios:
catches a deliberately-injected defect, passes when there is no defect,
counterexample minimization, deterministic-seed reproducibility, and
exception handling.
Run with:
    python3 -m unittest test_verifier -v
"""
import random
import unittest
from learning_harness.evaluation import quick_verifier as v
from learning_harness.evaluation.quick_memory_generalization import MemoryGeneralizationStore


class TestCatchesInjectedDefects(unittest.TestCase):
    """Each test builds the *same* fixed scenario + perturbation on the real
    store (expect PASS) and on a store with one hand-injected defect (expect
    the specific invariant to FAIL) -- demonstrating the verifier's
    sensitivity to each defect class."""

    def _fixed_scenario(self):
        rng = random.Random(123)
        return v.gen_scenario(rng, n_episodes=4), rng

    def test_catches_bad_confidence_formula_via_contradiction_invariant(self):
        specs, _ = self._fixed_scenario()
        real_report = v.run_case(MemoryGeneralizationStore, specs, "add_contradiction", random.Random(1))
        self.assertTrue(real_report.passed, msg=real_report.violations)
        mutant_report = v.run_case(v.MutantStoreBadConfidence, specs, "add_contradiction", random.Random(1))
        self.assertFalse(mutant_report.passed)
        names = {viol.invariant for viol in mutant_report.violations}
        self.assertIn("contradiction_strictly_decreases", names)

    def test_catches_bad_decay_sign_via_decay_monotonic_invariant(self):
        specs, _ = self._fixed_scenario()
        real_report = v.run_case(MemoryGeneralizationStore, specs, "none", random.Random(2))
        self.assertTrue(real_report.passed, msg=real_report.violations)
        mutant_report = v.run_case(v.MutantStoreBadDecay, specs, "none", random.Random(2))
        self.assertFalse(mutant_report.passed)
        names = {viol.invariant for viol in mutant_report.violations}
        self.assertIn("decay_monotonic", names)

    def test_catches_sensitive_leak_defect(self):
        specs, _ = self._fixed_scenario()
        real_report = v.run_case(MemoryGeneralizationStore, specs, "none", random.Random(3))
        self.assertTrue(real_report.passed, msg=real_report.violations)
        mutant_report = v.run_case(v.MutantStoreSensitiveLeak, specs, "none", random.Random(3))
        self.assertFalse(mutant_report.passed)
        names = {viol.invariant for viol in mutant_report.violations}
        self.assertIn("no_sensitive_leak", names)

    def test_catches_evidence_provenance_mismatch_defect(self):
        specs, _ = self._fixed_scenario()
        real_report = v.run_case(MemoryGeneralizationStore, specs, "none", random.Random(4))
        self.assertTrue(real_report.passed, msg=real_report.violations)
        mutant_report = v.run_case(v.MutantStoreEvidenceMismatch, specs, "none", random.Random(4))
        self.assertFalse(mutant_report.passed)
        names = {viol.invariant for viol in mutant_report.violations}
        self.assertIn("evidence_count_matches", names)

    def test_catches_no_decay_defect_via_decay_magnitude_invariant(self):
        # Regression: constant (never-decaying) confidence is monotonic, so
        # decay_monotonic alone missed it (0/600 in the 951 evaluation).
        specs, _ = self._fixed_scenario()
        real_report = v.run_case(MemoryGeneralizationStore, specs, "none", random.Random(2))
        self.assertTrue(real_report.passed, msg=real_report.violations)
        mutant_report = v.run_case(v.MutantStoreNoDecay, specs, "none", random.Random(2))
        self.assertFalse(mutant_report.passed)
        names = {viol.invariant for viol in mutant_report.violations}
        self.assertIn("decay_magnitude", names)
        self.assertNotIn("decay_monotonic", names)

    def test_catches_retrieve_flip_defect_via_retrieve_prediction_invariant(self):
        # Regression: no invariant called retrieve(), so flipped predictions
        # passed everything (0/600 in the 951 evaluation).
        specs, _ = self._fixed_scenario()
        real_report = v.run_case(MemoryGeneralizationStore, specs, "none", random.Random(2))
        self.assertTrue(real_report.passed, msg=real_report.violations)
        mutant_report = v.run_case(v.MutantStoreRetrieveFlip, specs, "none", random.Random(2))
        self.assertFalse(mutant_report.passed)
        names = {viol.invariant for viol in mutant_report.violations}
        self.assertIn("retrieve_prediction_matches_rule", names)

    def test_new_invariants_detect_mutants_across_suite_and_no_false_positive(self):
        # Suite-level: every generated case carries a rule, and both new
        # invariants run on every case, so detection should be total while
        # the real implementation stays at zero false positives.
        for store_cls, invariant in (
            (v.MutantStoreNoDecay, "decay_magnitude"),
            (v.MutantStoreRetrieveFlip, "retrieve_prediction_matches_rule"),
        ):
            failed = total = hits = 0
            for seed in range(5):
                summary, _ = v.run_verification_suite(seed=seed, n_cases=20, store_cls=store_cls)
                failed += summary["failed_cases"]
                total += summary["total_cases"]
                hits += summary["invariant_failure_counts"].get(invariant, 0)
            self.assertEqual((failed, hits), (total, total), msg=invariant)
        failed = total = 0
        for seed in range(5):
            summary, _ = v.run_verification_suite(
                seed=seed, n_cases=20, store_cls=MemoryGeneralizationStore
            )
            failed += summary["failed_cases"]
            total += summary["total_cases"]
        self.assertEqual(failed, 0, msg=f"false positives {failed}/{total}")


class TestPassesWithNoDefect(unittest.TestCase):

    def test_all_perturbation_kinds_pass_on_the_real_implementation(self):
        rng = random.Random(777)
        for kind in v.PERTURBATIONS:
            specs = v.gen_scenario(rng, n_episodes=5)
            report = v.run_case(MemoryGeneralizationStore, specs, kind, rng)
            self.assertTrue(report.passed, msg=f"{kind}: {report.violations}")

    def test_full_suite_passes_on_real_implementation(self):
        summary, _reports = v.run_verification_suite(seed=99, n_cases=25, store_cls=MemoryGeneralizationStore)
        self.assertEqual(summary["failed_cases"], 0, msg=summary)


class TestCounterexampleMinimization(unittest.TestCase):

    def test_minimization_shrinks_a_failing_contradiction_case(self):
        rng = random.Random(55)
        specs = v.gen_scenario(rng, n_episodes=9)  # 9 episodes, all one pattern/outcome
        report = v.run_case(v.MutantStoreBadConfidence, specs, "add_contradiction", random.Random(5))
        self.assertFalse(report.passed)
        self.assertTrue(any(viol.invariant == "contradiction_strictly_decreases" for viol in report.violations))
        minimized = v.minimize_counterexample(
            v.MutantStoreBadConfidence, specs, "add_contradiction",
            "contradiction_strictly_decreases", seed=5,
        )
        self.assertLessEqual(len(minimized), len(specs))
        # The minimal reproduction of "a contradiction doesn't lower a buggy
        # confidence" needs at most 2 episodes: one original + its clone.
        self.assertLessEqual(len(minimized), 2)
        final_report = v.run_case(v.MutantStoreBadConfidence, minimized, "add_contradiction", random.Random(5))
        self.assertTrue(any(viol.invariant == "contradiction_strictly_decreases" for viol in final_report.violations))

    def test_minimization_is_a_noop_when_the_case_does_not_fail(self):
        rng = random.Random(56)
        specs = v.gen_scenario(rng, n_episodes=6)
        minimized = v.minimize_counterexample(
            MemoryGeneralizationStore, specs, "add_contradiction",
            "contradiction_strictly_decreases", seed=6,
        )
        self.assertEqual(len(minimized), len(specs))


class TestDeterministicSeedReproducibility(unittest.TestCase):

    def test_same_seed_produces_identical_summary(self):
        summary1, reports1 = v.run_verification_suite(seed=42, n_cases=15, store_cls=MemoryGeneralizationStore)
        summary2, reports2 = v.run_verification_suite(seed=42, n_cases=15, store_cls=MemoryGeneralizationStore)
        self.assertEqual(summary1, summary2)
        self.assertEqual([r.case_id for r in reports1], [r.case_id for r in reports2])
        self.assertEqual([r.passed for r in reports1], [r.passed for r in reports2])

    def test_different_seeds_can_produce_different_case_ids(self):
        summary1, reports1 = v.run_verification_suite(seed=1, n_cases=10, store_cls=MemoryGeneralizationStore)
        summary2, reports2 = v.run_verification_suite(seed=2, n_cases=10, store_cls=MemoryGeneralizationStore)
        ids1 = [r.case_id for r in reports1]
        ids2 = [r.case_id for r in reports2]
        self.assertNotEqual(ids1, ids2)


class TestExceptionHandling(unittest.TestCase):

    def test_suite_reports_exceptions_instead_of_crashing(self):
        summary, reports = v.run_verification_suite(seed=7, n_cases=3, store_cls=v.ExplodingStore)
        self.assertEqual(summary["failed_cases"], summary["total_cases"])
        self.assertTrue(any(viol.invariant == "exception" for r in reports for viol in r.violations))

    def test_run_case_propagates_unknown_perturbation_kind(self):
        rng = random.Random(8)
        specs = v.gen_scenario(rng, n_episodes=3)
        with self.assertRaises(ValueError):
            v.run_case(MemoryGeneralizationStore, specs, "not_a_real_perturbation", rng)

    def test_differential_oracle_handles_empty_scenario(self):
        ok, _msg = v.differential_incremental_vs_batch(MemoryGeneralizationStore, [], lambda: 0.0)
        self.assertTrue(ok)
if __name__ == "__main__":
    unittest.main(verbosity=2)
