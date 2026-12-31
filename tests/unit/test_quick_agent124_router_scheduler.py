"""Tests for the router + scheduler integration: scoring, degrade/fallback,
priority ordering, retries with exponential backoff, circuit breaking,
timeouts, cancellation, and idempotency dedupe.
"""

import unittest

from learning_harness.harness.quick_agent124.contracts import ContractRegistry
from learning_harness.harness.quick_agent124.memory import InMemoryMemoryStore
from learning_harness.harness.quick_agent124.models import ExecutionResult, HealthStatus, RetryPolicy, Target, Task
from learning_harness.harness.quick_agent124.pipeline import register_default_contracts
from learning_harness.harness.quick_agent124.router import Router, ScoringWeights
from learning_harness.harness.quick_agent124.scheduler import LocalFakeExecutor, ManualClock, Scheduler, TaskStatus


def make_memory(clock):
    registry = ContractRegistry()
    register_default_contracts(registry)
    return InMemoryMemoryStore(registry, clock), registry


class RouterScoringTest(unittest.TestCase):
    def setUp(self):
        self.clock = ManualClock(0.0)
        self.router = Router(self.clock, weights=ScoringWeights())
        self.router.register_target(
            Target("fast_expensive", frozenset({"chat"}), cost_per_1k_tokens=1.0, base_latency_ms=10.0, load=0.0)
        )
        self.router.register_target(
            Target("slow_cheap", frozenset({"chat"}), cost_per_1k_tokens=0.1, base_latency_ms=900.0, load=0.0)
        )
        self.router.register_target(
            Target("no_capability", frozenset({"image"}), cost_per_1k_tokens=0.1, base_latency_ms=10.0)
        )
        self.router.register_target(
            Target("down_target", frozenset({"chat"}), health=HealthStatus.DOWN)
        )

    def test_missing_capability_is_eliminated_with_reason(self):
        task = Task("t1", frozenset({"chat"}))
        decision = self.router.route(task)
        cand = next(c for c in decision.candidates if c.target_id == "no_capability")
        self.assertTrue(cand.eliminated)
        self.assertIn("missing capabilities", cand.elimination_reason)

    def test_down_health_is_eliminated(self):
        task = Task("t1", frozenset({"chat"}))
        decision = self.router.route(task)
        cand = next(c for c in decision.candidates if c.target_id == "down_target")
        self.assertTrue(cand.eliminated)
        self.assertEqual(cand.elimination_reason, "health=DOWN")

    def test_latency_dominant_weighting_prefers_fast_target(self):
        weights = ScoringWeights(health=0.1, cost=0.1, latency=0.7, load=0.1)
        router = Router(self.clock, weights=weights)
        router.register_target(Target("fast", frozenset({"chat"}), cost_per_1k_tokens=1.0, base_latency_ms=10.0))
        router.register_target(Target("slow", frozenset({"chat"}), cost_per_1k_tokens=0.1, base_latency_ms=900.0))
        decision = router.route(Task("t1", frozenset({"chat"})))
        self.assertEqual(decision.chosen_target, "fast")

    def test_cost_dominant_weighting_prefers_cheap_target(self):
        weights = ScoringWeights(health=0.1, cost=0.7, latency=0.1, load=0.1)
        router = Router(self.clock, weights=weights)
        router.register_target(Target("fast", frozenset({"chat"}), cost_per_1k_tokens=1.0, base_latency_ms=10.0))
        router.register_target(Target("slow_cheap", frozenset({"chat"}), cost_per_1k_tokens=0.1, base_latency_ms=900.0))
        decision = router.route(Task("t1", frozenset({"chat"})))
        self.assertEqual(decision.chosen_target, "slow_cheap")

    def test_no_eligible_target_yields_none_with_reason(self):
        task = Task("t1", frozenset({"video"}))
        decision = self.router.route(task)
        self.assertIsNone(decision.chosen_target)
        self.assertIn("no eligible target", decision.reason)

    def test_circuit_breaker_opens_after_threshold_and_cools_down(self):
        router = Router(self.clock, failure_threshold=2, cooldown_s=10.0)
        router.register_target(Target("x", frozenset({"chat"})))
        router.report_result("x", False)
        router.report_result("x", False)  # breaker should now be open
        decision = router.route(Task("t1", frozenset({"chat"})))
        self.assertIsNone(decision.chosen_target)
        cand = decision.candidates[0]
        self.assertTrue(cand.eliminated)
        self.assertIn("circuit breaker open", cand.elimination_reason)

        self.clock.advance(11.0)
        decision2 = router.route(Task("t2", frozenset({"chat"})))
        self.assertEqual(decision2.chosen_target, "x")


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.clock = ManualClock(0.0)
        self.memory, self.registry = make_memory(self.clock)

    def _scheduler_with_targets(self, max_concurrency=2, behavior=None, rng_seed=0):
        import random

        router = Router(self.clock)
        router.register_target(Target("A", frozenset({"chat"}), base_latency_ms=10.0))
        router.register_target(Target("B", frozenset({"chat"}), base_latency_ms=10.0))
        executor = LocalFakeExecutor(rng=random.Random(rng_seed), behavior=behavior)
        scheduler = Scheduler(router, executor, self.clock, memory=self.memory, contracts=self.registry, max_concurrency=max_concurrency)
        return scheduler, router

    def test_priority_ordering_runs_higher_priority_first(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        low = Task("low", frozenset({"chat"}), priority=1, timeout_s=10.0)
        high = Task("high", frozenset({"chat"}), priority=10, timeout_s=10.0)
        scheduler.submit(low)
        scheduler.submit(high)
        scheduler.run_until_idle()
        events = scheduler.events()
        starts = [e.task_id for e in events if e.kind == "execution_started"]
        self.assertEqual(starts, ["high", "low"])
        self.assertEqual(scheduler.get_status("high"), TaskStatus.SUCCEEDED)
        self.assertEqual(scheduler.get_status("low"), TaskStatus.SUCCEEDED)

    def test_retry_with_exponential_backoff_then_success_on_fallback_target(self):
        attempts = {"count": 0}

        def behavior(task, target, attempt, rng):
            attempts["count"] += 1
            if target.target_id == "A":
                return ExecutionResult(task.task_id, target.target_id, attempt, success=False, error="boom", duration_s=0.1)
            return ExecutionResult(task.task_id, target.target_id, attempt, success=True, duration_s=0.1, tokens_used=5)

        scheduler, router = self._scheduler_with_targets(max_concurrency=1, behavior=behavior)
        # make "A" the only initial top choice by giving it lower cost (higher score)
        router.update_target("A", cost_per_1k_tokens=0.0)
        router.update_target("B", cost_per_1k_tokens=1.0)
        task = Task("t1", frozenset({"chat"}), retry_policy=RetryPolicy(max_retries=2, base_delay_s=1.0, multiplier=2.0))
        scheduler.submit(task)
        scheduler.run_until_idle()

        self.assertEqual(scheduler.get_status("t1"), TaskStatus.SUCCEEDED)
        result = scheduler.get_result("t1")
        self.assertEqual(result.target_id, "B")  # degraded/fell back to the other target
        retry_events = [e for e in scheduler.events() if e.kind == "retry_scheduled"]
        self.assertEqual(len(retry_events), 1)
        self.assertAlmostEqual(retry_events[0].details["delay_s"], 1.0)  # base_delay * multiplier**0

    def test_retries_exhausted_marks_task_failed(self):
        def always_fail(task, target, attempt, rng):
            return ExecutionResult(task.task_id, target.target_id, attempt, success=False, error="down", duration_s=0.05)

        scheduler, router = self._scheduler_with_targets(max_concurrency=1, behavior=always_fail)
        task = Task("t1", frozenset({"chat"}), retry_policy=RetryPolicy(max_retries=1, base_delay_s=0.1))
        scheduler.submit(task)
        scheduler.run_until_idle()
        self.assertEqual(scheduler.get_status("t1"), TaskStatus.FAILED)

    def test_timeout_triggers_failure_and_retry(self):
        def slow(task, target, attempt, rng):
            return ExecutionResult(task.task_id, target.target_id, attempt, success=True, duration_s=5.0)

        scheduler, router = self._scheduler_with_targets(max_concurrency=1, behavior=slow)
        task = Task("t1", frozenset({"chat"}), timeout_s=1.0, retry_policy=RetryPolicy(max_retries=1, base_delay_s=0.1))
        scheduler.submit(task)
        scheduler.run_until_idle()
        self.assertEqual(scheduler.get_status("t1"), TaskStatus.FAILED)
        timeout_events = [e for e in scheduler.events() if e.kind == "execution_finished" and not e.details["success"]]
        self.assertTrue(len(timeout_events) >= 1)

    def test_deadline_exceeded_fails_without_execution(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        self.clock.advance(100.0)
        task = Task("t1", frozenset({"chat"}), deadline_s=5.0)
        scheduler.submit(task)
        scheduler.run_until_idle()
        self.assertEqual(scheduler.get_status("t1"), TaskStatus.FAILED)

    def test_no_route_fails_task(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        task = Task("t1", frozenset({"unsupported_capability"}))
        scheduler.submit(task)
        scheduler.run_until_idle()
        self.assertEqual(scheduler.get_status("t1"), TaskStatus.FAILED)

    def test_cancel_queued_task(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        task = Task("t1", frozenset({"chat"}))
        scheduler.submit(task)
        cancelled = scheduler.cancel("t1")
        self.assertTrue(cancelled)
        scheduler.run_until_idle()
        self.assertEqual(scheduler.get_status("t1"), TaskStatus.CANCELLED)

    def test_idempotency_dedup_skips_duplicate_inflight_submission(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        t1 = Task("t1", frozenset({"chat"}), idempotency_key="shared-key")
        t2 = Task("t2", frozenset({"chat"}), idempotency_key="shared-key")
        r1 = scheduler.submit(t1)
        r2 = scheduler.submit(t2)
        self.assertTrue(r1["accepted"])
        self.assertFalse(r2["accepted"])
        self.assertEqual(r2["reason"], "idempotent_dedup")

    def test_idempotency_short_circuits_after_success(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        t1 = Task("t1", frozenset({"chat"}), idempotency_key="shared-key")
        scheduler.submit(t1)
        scheduler.run_until_idle()
        self.assertEqual(scheduler.get_status("t1"), TaskStatus.SUCCEEDED)

        t2 = Task("t2", frozenset({"chat"}), idempotency_key="shared-key")
        r2 = scheduler.submit(t2)
        self.assertFalse(r2["accepted"])
        self.assertEqual(r2["reason"], "idempotent_short_circuit")

    def test_max_concurrency_limits_parallel_running_tasks(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        router.register_target(Target("C", frozenset({"chat"}), base_latency_ms=10.0))
        for i in range(3):
            scheduler.submit(Task(f"t{i}", frozenset({"chat"})))

        scheduler.run_until_idle()
        running_counts = []
        current = 0
        for e in scheduler.events():
            if e.kind == "execution_started":
                current += 1
            if e.kind == "execution_finished":
                current -= 1
            running_counts.append(current)
        self.assertLessEqual(max(running_counts), 1)
        for i in range(3):
            self.assertEqual(scheduler.get_status(f"t{i}"), TaskStatus.SUCCEEDED)

    def test_routing_decisions_and_execution_results_persisted_to_memory(self):
        scheduler, router = self._scheduler_with_targets(max_concurrency=1)
        scheduler.submit(Task("t1", frozenset({"chat"})))
        scheduler.run_until_idle()
        routing_entries = self.memory.query(namespace="routing")
        execution_entries = self.memory.query(namespace="execution")
        self.assertTrue(len(routing_entries) >= 1)
        self.assertTrue(len(execution_entries) >= 1)
        self.assertEqual(execution_entries[0].value["task_id"], "t1")


if __name__ == "__main__":
    unittest.main()
