"""End-to-end test: submit a task with a real context -> compress it against
the task's token budget -> route it -> schedule/execute it with the local
fake executor -> persist routing decisions, execution results, and
compression stats through the contract-enforced memory layer -> restore an
archived original message by its reference id.
"""

import unittest

from learning_harness.harness.quick_agent124.compression import Message
from learning_harness.harness.quick_agent124.models import RetryPolicy, Task
from learning_harness.harness.quick_agent124.pipeline import build_default_pipeline


class PipelineEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.pipeline = build_default_pipeline(seed=7, max_concurrency=2)

    def _context(self):
        return [
            Message("sys", "system", "You are a helpful summarization assistant.", 0, is_system=True),
            Message(
                "ctx1", "user",
                "Background report: revenue grew 12.5 percent in region EUROPE2024Q3 driven by "
                "SKU A10293847 sales. There is a lot of extra narrative filler here that does not "
                "carry much unique information and can safely be compressed away without losing "
                "any of the numbers or identifiers that matter for downstream decisions.",
                1,
            ),
            Message(
                "ctx2", "assistant",
                "Noted. Also flagging ticket REQ-556677 for follow-up and the code snippet "
                "`retry_count += 1` used in the fix.",
                2,
            ),
            Message("recent", "user", "Summarize the above for the weekly report.", 3),
        ]

    def test_end_to_end_success_path(self):
        task = Task(
            task_id="job-1",
            capabilities=frozenset({"chat", "summarize"}),
            priority=5,
            token_budget=60,
            retry_policy=RetryPolicy(max_retries=2, base_delay_s=0.5),
            timeout_s=5.0,
        )
        result = self.pipeline.submit_and_run(task, self._context())

        self.assertTrue(result.accepted)
        self.assertEqual(result.status, "succeeded")
        self.assertLessEqual(result.compression_tokens_after, task.token_budget)
        self.assertGreater(result.compression_tokens_before, result.compression_tokens_after)
        self.assertIsNotNone(result.restored_sample)

        # routing decisions and execution results both landed in the contract-backed memory
        routing_entries = self.pipeline.memory.query(namespace="routing")
        execution_entries = self.pipeline.memory.query(namespace="execution")
        summary_entries = self.pipeline.memory.query(namespace="compression")
        self.assertTrue(len(routing_entries) >= 1)
        self.assertTrue(len(execution_entries) >= 1)
        self.assertTrue(len(summary_entries) >= 1)
        self.assertEqual(summary_entries[0].value["task_id"], "job-1")

        # archived originals are independently queryable and re-validated on read
        archived = self.pipeline.memory.query(namespace="compression_archive")
        self.assertTrue(len(archived) >= 1)

    def test_end_to_end_restores_exact_original_text_for_a_compressed_message(self):
        task = Task(
            task_id="job-2",
            capabilities=frozenset({"chat", "summarize"}),
            priority=1,
            token_budget=200,
        )
        context = self._context()
        result = self.pipeline.submit_and_run(task, context)
        self.assertEqual(result.status, "succeeded")

        original_ctx1 = next(m.content for m in context if m.msg_id == "ctx1")
        archived_entries = self.pipeline.memory.query(namespace="compression_archive")
        match = next(e for e in archived_entries if e.value["source_msg_id"] == "ctx1")
        restored = self.pipeline.compressor.restore(match.key)
        self.assertEqual(restored, original_ctx1)

    def test_token_budget_too_small_is_refused_before_scheduling(self):
        task = Task(
            task_id="job-3",
            capabilities=frozenset({"chat"}),
            token_budget=1,  # smaller than even the protected system+recent messages
        )
        result = self.pipeline.submit_and_run(task, self._context())
        self.assertFalse(result.accepted)
        self.assertEqual(result.status, "token_budget_exceeded_protected_content")
        # the task must never have been scheduled/executed
        execution_entries = [
            e for e in self.pipeline.memory.query(namespace="execution") if e.value["task_id"] == "job-3"
        ]
        self.assertEqual(execution_entries, [])

    def test_idempotent_resubmission_short_circuits_via_pipeline(self):
        task1 = Task(
            task_id="job-4a",
            capabilities=frozenset({"chat", "summarize"}),
            token_budget=200,
            idempotency_key="weekly-report",
        )
        result1 = self.pipeline.submit_and_run(task1, self._context())
        self.assertEqual(result1.status, "succeeded")

        task2 = Task(
            task_id="job-4b",
            capabilities=frozenset({"chat", "summarize"}),
            token_budget=200,
            idempotency_key="weekly-report",
        )
        result2 = self.pipeline.submit_and_run(task2, self._context())
        self.assertFalse(result2.accepted)
        self.assertEqual(result2.status, "succeeded")


if __name__ == "__main__":
    unittest.main()
