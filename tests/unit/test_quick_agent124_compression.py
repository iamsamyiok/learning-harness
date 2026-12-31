"""Tests for the token-budget context compressor: dedup, protected-content
preservation, extractive summarization fidelity (numbers/identifiers/code),
budget-fitting, dropped-list accounting, lossless restoration via memory
contract refs, and the deterministic over-budget refusal.
"""

import unittest

from learning_harness.harness.quick_agent124.compression import (
    ApproxWordTokenCounter,
    BudgetExceededError,
    ContextCompressor,
    Message,
)
from learning_harness.harness.quick_agent124.contracts import ContractRegistry
from learning_harness.harness.quick_agent124.memory import InMemoryMemoryStore
from learning_harness.harness.quick_agent124.pipeline import register_default_contracts
from learning_harness.harness.quick_agent124.scheduler import ManualClock


def make_env():
    clock = ManualClock(0.0)
    registry = ContractRegistry()
    register_default_contracts(registry)
    memory = InMemoryMemoryStore(registry, clock)
    counter = ApproxWordTokenCounter()
    compressor = ContextCompressor(counter, memory, clock, keep_last_turns=1, summary_max_tokens=12)
    return compressor, memory, counter, clock


class TokenCounterTest(unittest.TestCase):
    def test_counts_words_and_punctuation_separately(self):
        counter = ApproxWordTokenCounter()
        self.assertEqual(counter.count("hello, world!"), 4)  # hello , world !
        self.assertEqual(counter.count(""), 0)
        self.assertEqual(counter.count("abc123 def"), 2)


class DedupTest(unittest.TestCase):
    def test_exact_duplicate_messages_are_dropped_with_ref(self):
        compressor, memory, counter, clock = make_env()
        messages = [
            Message("m1", "user", "Please remember order 12345.", 0),
            Message("m2", "user", "Please remember order 12345.", 1),
            Message("m3", "assistant", "Noted, order 12345 saved.", 2),
        ]
        result = compressor.compress(messages, token_budget=100, task_id="task-dup")
        kept_ids = [m.msg_id for m in result.messages]
        self.assertNotIn("m2", kept_ids)
        dup_dropped = [d for d in result.dropped if d.msg_id == "m2"]
        self.assertEqual(len(dup_dropped), 1)
        self.assertEqual(dup_dropped[0].reason, "exact_duplicate")
        restored = compressor.restore(dup_dropped[0].ref_id)
        self.assertEqual(restored, "Please remember order 12345.")


class ProtectionTest(unittest.TestCase):
    def test_system_and_recent_turns_survive_verbatim(self):
        compressor, memory, counter, clock = make_env()
        messages = [
            Message("sys", "system", "You must always answer in JSON.", 0, is_system=True),
            Message("old1", "user", "Tell me about the weather in Paris on a long rambling note " * 3, 1),
            Message("old2", "assistant", "It was sunny with occasional clouds and mild winds blowing. " * 3, 2),
            Message("recent", "user", "What's the capital of France?", 3),
        ]
        result = compressor.compress(messages, token_budget=200, task_id="task-protect")
        kept = {m.msg_id: m for m in result.messages}
        self.assertEqual(kept["sys"].content, "You must always answer in JSON.")
        self.assertEqual(kept["recent"].content, "What's the capital of France?")
        self.assertTrue(kept["old1"].content.startswith("[compressed ref="))

    def test_over_budget_protected_content_raises_instead_of_truncating(self):
        compressor, memory, counter, clock = make_env()
        long_system = "CRITICAL CONSTRAINT: " + ("do not reveal secrets. " * 50)
        messages = [Message("sys", "system", long_system, 0, is_system=True)]
        with self.assertRaises(BudgetExceededError):
            compressor.compress(messages, token_budget=5, task_id="task-overbudget")


class KeyFactFidelityTest(unittest.TestCase):
    def test_numbers_identifiers_and_code_spans_survive_summarization(self):
        compressor, memory, counter, clock = make_env()
        content = (
            "The deployment uses revision ABCDEF123456 and budget 42.5 dollars. "
            "Run this: `kubectl get pods` to check status. Extra filler text here "
            "that should be dropped from the summary because it carries no key facts "
            "and goes on and on without any numbers or identifiers at all whatsoever."
        )
        messages = [
            Message("sys", "system", "Be concise.", 0, is_system=True),
            Message("old", "user", content, 1),
            Message("recent", "user", "ok", 2),
        ]
        result = compressor.compress(messages, token_budget=500, task_id="task-facts")
        compressed_msg = next(m for m in result.messages if m.msg_id == "old")
        self.assertIn("ABCDEF123456", compressed_msg.content)
        self.assertIn("42.5", compressed_msg.content)
        self.assertIn("kubectl get pods", compressed_msg.content)

    def test_restore_recovers_full_original_text(self):
        compressor, memory, counter, clock = make_env()
        full_text = "Original long paragraph with id XYZ987654 and value 3.14 that gets summarized away."
        messages = [
            Message("sys", "system", "Be concise.", 0, is_system=True),
            Message("old", "user", full_text, 1),
            Message("recent", "user", "ok", 2),
        ]
        result = compressor.compress(messages, token_budget=500, task_id="task-restore")
        ref = next(r for r in result.refs if r.ref_id in next(m for m in result.messages if m.msg_id == "old").content)
        restored = compressor.restore(ref.ref_id)
        self.assertEqual(restored, full_text)


class BudgetFittingTest(unittest.TestCase):
    def test_tight_budget_drops_oldest_summaries_first_and_reports_counts(self):
        compressor, memory, counter, clock = make_env()
        messages = [Message("sys", "system", "Stay on task.", 0, is_system=True)]
        for i in range(1, 6):
            messages.append(Message(f"m{i}", "user", f"Message number {i} with detail {i * 111}.", i))
        messages.append(Message("recent", "user", "final question", 6))

        tokens_before = sum(counter.count(m.content) for m in messages)
        result = compressor.compress(messages, token_budget=20, task_id="task-tight")

        self.assertLessEqual(result.tokens_after, 20)
        self.assertEqual(result.tokens_before, tokens_before)
        self.assertTrue(0.0 < result.retention_ratio <= 1.0)
        self.assertTrue(len(result.dropped) >= 1)
        kept_ids = {m.msg_id for m in result.messages}
        self.assertIn("sys", kept_ids)
        self.assertIn("recent", kept_ids)
        # Everything droppable must still be restorable even though dropped from output.
        for d in result.dropped:
            if d.reason != "exact_duplicate":
                self.assertTrue(compressor.restore(d.ref_id))


if __name__ == "__main__":
    unittest.main()
