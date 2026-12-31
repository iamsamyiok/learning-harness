"""Context token-budget compressor.

Given a list of Messages and a token budget, produce a CompressionResult
that fits the budget while:
  - deduplicating exact repeats,
  - always keeping system messages and the most recent `keep_last_turns`
    non-system messages verbatim,
  - extractively summarizing older messages while preserving numbers,
    identifiers, and code spans,
  - archiving every piece of content that is summarized or dropped into the
    memory contract layer under a deterministic, content-addressed ref id so
    it can be losslessly restored later,
  - reporting token counts before/after, retention ratio, and a dropped list,
  - refusing (raising BudgetExceededError) rather than silently truncating
    system/critical content when even the protected set exceeds budget.
"""

import hashlib
import re
from dataclasses import dataclass, field
from typing import Protocol

from .contracts import ContractRegistry
from .memory import MemoryEntry, MemoryStore

_TOKEN_PATTERN = re.compile(r"\w+|[^\w\s]")
_NUMBER_PATTERN = re.compile(r"-?\d+(?:\.\d+)?")
_IDENTIFIER_PATTERN = re.compile(r"\b[A-Za-z]+-?\d[\w-]*\b|\b\d+[A-Za-z][\w-]*\b")
_CODE_SPAN_PATTERN = re.compile(r"```.*?```|`[^`]+`", re.DOTALL)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


class TokenCounter(Protocol):
    def count(self, text: str) -> int: ...


class ApproxWordTokenCounter:
    """Deterministic standard-library token counter.

    Algorithm: tokenize with the regex r"\\w+|[^\\w\\s]" -- every run of
    word characters is one token, and every individual punctuation/symbol
    character is its own token (whitespace is never a token). This is a
    documented, fully deterministic approximation of subword tokenization,
    requiring no external tokenizer library.
    """

    def count(self, text: str) -> int:
        if not text:
            return 0
        return len(_TOKEN_PATTERN.findall(text))


@dataclass
class Message:
    """One message in a conversational / task context."""

    msg_id: str
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str
    turn_index: int
    is_system: bool = False
    timestamp: float = 0.0


@dataclass
class DroppedItem:
    """Record of content removed from the final compressed context."""

    msg_id: str
    ref_id: str
    reason: str
    tokens_saved: int


@dataclass
class CompressionRef:
    """Pointer from a ref_id back to the memory entry holding the original text."""

    ref_id: str
    namespace: str
    key: str


@dataclass
class CompressionResult:
    messages: list[Message]
    tokens_before: int
    tokens_after: int
    retention_ratio: float
    dropped: list[DroppedItem] = field(default_factory=list)
    refs: list[CompressionRef] = field(default_factory=list)


class BudgetExceededError(Exception):
    """Raised when the budget cannot be met without truncating protected content.

    This is a deterministic, loud failure: the system never silently drops
    system messages or the most recent turns to force-fit a budget.
    """


ARCHIVE_NAMESPACE = "compression_archive"


def _ref_id(task_id: str, msg_id: str, content: str) -> str:
    digest = hashlib.sha256(f"{task_id}:{msg_id}:{content}".encode("utf-8")).hexdigest()[:16]
    return f"ref-{digest}"


def _extract_key_facts(text: str) -> list[str]:
    """Extract code spans, identifiers (alphanumeric tokens mixing letters and
    digits, e.g. ticket/SKU/revision ids), and standalone numbers, in that
    priority order. Identifiers are extracted before plain numbers so that a
    digit run embedded in an identifier (e.g. "ABCDEF123456") is not also
    reported as a separate bare number.
    """
    facts: list[str] = []
    facts.extend(_CODE_SPAN_PATTERN.findall(text))
    remainder = _CODE_SPAN_PATTERN.sub(" ", text)
    facts.extend(_IDENTIFIER_PATTERN.findall(remainder))
    remainder_no_ids = _IDENTIFIER_PATTERN.sub(" ", remainder)
    facts.extend(_NUMBER_PATTERN.findall(remainder_no_ids))
    seen: set[str] = set()
    unique: list[str] = []
    for f in facts:
        if f not in seen:
            seen.add(f)
            unique.append(f)
    return unique


def _summarize(text: str, counter: TokenCounter, max_tokens: int) -> str:
    """Extractive summary that prioritizes key-fact fidelity over narrative.

    Preference order when the full narrative + facts do not fit max_tokens:
    1. narrative sentence + all facts (best case, nothing lost)
    2. all facts alone (narrative dropped first -- facts are never dropped
       to make room for narrative)
    3. as many facts as fit, trimmed from the least-recently-extracted end
    4. if there were no facts at all, fall back to a trimmed narrative
    """
    sentences = _SENTENCE_SPLIT.split(text.strip())
    first_sentence = sentences[0] if sentences else ""
    facts = _extract_key_facts(text)
    facts_text = " ".join(facts)

    if not facts:
        words = first_sentence.split()
        while words and counter.count(" ".join(words)) > max_tokens:
            words.pop()
        return " ".join(words)

    full = (first_sentence + " " + facts_text).strip()
    if counter.count(full) <= max_tokens:
        return full
    if counter.count(facts_text) <= max_tokens:
        return facts_text
    trimmed = list(facts)
    while len(trimmed) > 1 and counter.count(" ".join(trimmed)) > max_tokens:
        trimmed.pop()
    return " ".join(trimmed)


class ContextCompressor:
    """Compresses message lists into a token budget with lossless archival."""

    def __init__(
        self,
        counter: TokenCounter,
        memory: MemoryStore,
        clock,
        keep_last_turns: int = 2,
        summary_max_tokens: int = 24,
    ) -> None:
        self._counter = counter
        self._memory = memory
        self._clock = clock
        self._keep_last_turns = keep_last_turns
        self._summary_max_tokens = summary_max_tokens

    def _archive(self, task_id: str, message: Message, reason: str) -> str:
        ref_id = _ref_id(task_id, message.msg_id, message.content)
        now = self._clock.now()
        entry = MemoryEntry(
            namespace=ARCHIVE_NAMESPACE,
            key=ref_id,
            entry_type="compressed_content",
            schema_version=1,
            value={
                "task_id": task_id,
                "source_msg_id": message.msg_id,
                "role": message.role,
                "original_content": message.content,
                "reason": reason,
            },
            provenance="context_compressor",
            confidence=1.0,
            created_at=now,
            updated_at=now,
        )
        self._memory.put(entry)
        return ref_id

    def restore(self, ref_id: str) -> str:
        """Recover the original full text archived under `ref_id`."""
        entry = self._memory.get(ARCHIVE_NAMESPACE, ref_id)
        if entry is None:
            raise KeyError(f"no archived content for ref_id={ref_id!r} (expired, deleted, or unknown)")
        return entry.value["original_content"]

    def compress(self, messages: list[Message], token_budget: int, task_id: str) -> CompressionResult:
        if token_budget <= 0:
            raise ValueError("token_budget must be > 0")

        tokens_before = sum(self._counter.count(m.content) for m in messages)

        # 1. exact-duplicate dedup (keep first occurrence, archive the rest)
        seen_content: dict[str, Message] = {}
        deduped: list[Message] = []
        dropped: list[DroppedItem] = []
        refs: list[CompressionRef] = []

        for m in messages:
            norm = f"{m.role}\x00{m.content.strip()}"
            if norm in seen_content:
                ref_id = self._archive(task_id, m, "exact_duplicate")
                refs.append(CompressionRef(ref_id, ARCHIVE_NAMESPACE, ref_id))
                dropped.append(DroppedItem(m.msg_id, ref_id, "exact_duplicate", self._counter.count(m.content)))
                continue
            seen_content[norm] = m
            deduped.append(m)

        # 2. partition protected (system + last N non-system turns) vs compressible
        system_msgs = [m for m in deduped if m.is_system]
        non_system = [m for m in deduped if not m.is_system]
        recent = non_system[-self._keep_last_turns:] if self._keep_last_turns > 0 else []
        recent_ids = {m.msg_id for m in recent}
        protected = system_msgs + recent
        compressible = [m for m in non_system if m.msg_id not in recent_ids]

        protected_tokens = sum(self._counter.count(m.content) for m in protected)
        if protected_tokens > token_budget:
            raise BudgetExceededError(
                f"protected content alone needs {protected_tokens} tokens, "
                f"exceeding budget {token_budget}; refusing to truncate system "
                f"messages or recent turns"
            )

        # 3. extractive-summarize the compressible middle, archiving originals
        summarized: list[Message] = []
        for m in compressible:
            original_tokens = self._counter.count(m.content)
            summary_text = _summarize(m.content, self._counter, self._summary_max_tokens)
            ref_id = self._archive(task_id, m, "summarized")
            refs.append(CompressionRef(ref_id, ARCHIVE_NAMESPACE, ref_id))
            new_content = f"[compressed ref={ref_id}] {summary_text}"
            summarized.append(
                Message(m.msg_id, m.role, new_content, m.turn_index, m.is_system, m.timestamp)
            )
            saved = original_tokens - self._counter.count(new_content)
            if saved > 0:
                dropped.append(DroppedItem(m.msg_id, ref_id, "summarized", saved))

        # 4. greedily fit summarized messages (most recent first) within remaining budget
        remaining_budget = token_budget - protected_tokens
        summarized_sorted = sorted(summarized, key=lambda m: m.turn_index, reverse=True)
        kept_summarized: list[Message] = []
        for m in summarized_sorted:
            cost = self._counter.count(m.content)
            if cost <= remaining_budget:
                kept_summarized.append(m)
                remaining_budget -= cost
            else:
                ref_match = re.search(r"ref=(ref-[0-9a-f]+)", m.content)
                ref_id = ref_match.group(1) if ref_match else "unknown"
                dropped.append(DroppedItem(m.msg_id, ref_id, "dropped_for_budget", cost))

        final = sorted(protected + kept_summarized, key=lambda m: m.turn_index)
        tokens_after = sum(self._counter.count(m.content) for m in final)
        retention_ratio = (tokens_after / tokens_before) if tokens_before > 0 else 1.0

        return CompressionResult(
            messages=final,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            retention_ratio=retention_ratio,
            dropped=dropped,
            refs=refs,
        )
