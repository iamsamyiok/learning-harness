"""Memory layer with contract enforcement: schema-validated, versioned,
namespaced key/value storage with provenance, confidence, TTL, sensitivity,
optimistic concurrency, soft delete, migration, and an audit log.

Two implementations are provided:
- InMemoryMemoryStore: pure dict-backed store.
- JsonFileMemoryStore: subclasses the in-memory store and persists every
  mutation to a JSON file on disk (and reloads from it on construction).

Both re-validate payloads against the ContractRegistry on *every* write and
*every* read, so a record that became invalid (e.g. after a contract was
tightened) is never silently served.
"""

import json
import os
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from .contracts import ContractRegistry, ContractViolation, VersionConflict
from .models import Sensitivity


@dataclass
class MemoryEntry:
    """A single memory record.

    value: an arbitrary JSON-serializable dict; validated against the
        Contract registered for (entry_type, schema_version).
    provenance: free-text description of where this entry came from
        (e.g. "scheduler", "router", "context_compressor").
    confidence: in [0.0, 1.0].
    ttl_s: seconds after created_at after which the entry is considered
        expired; None means it never expires.
    version: optimistic-concurrency version counter, starts at 1 on create
        and increments by 1 on every successful put/soft_delete.
    """

    namespace: str
    key: str
    entry_type: str
    schema_version: int
    value: dict[str, Any]
    provenance: str
    confidence: float
    created_at: float
    updated_at: float
    ttl_s: float | None = None
    sensitivity: Sensitivity = Sensitivity.INTERNAL
    tags: frozenset[str] = field(default_factory=frozenset)
    version: int = 1
    tombstoned: bool = False

    def is_expired(self, now: float) -> bool:
        if self.ttl_s is None:
            return False
        return now > (self.created_at + self.ttl_s)

    def to_json_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["sensitivity"] = self.sensitivity.value
        d["tags"] = sorted(self.tags)
        return d

    @staticmethod
    def from_json_dict(d: dict[str, Any]) -> "MemoryEntry":
        d = dict(d)
        d["sensitivity"] = Sensitivity(d["sensitivity"])
        d["tags"] = frozenset(d.get("tags", []))
        return MemoryEntry(**d)


@dataclass
class AuditEntry:
    """One append-only audit-log record of a memory operation."""

    seq: int
    timestamp: float
    operation: str
    namespace: str
    key: str
    success: bool
    detail: str


class EnvelopeValidationError(Exception):
    """Raised when the memory envelope itself (not the `value` payload) is invalid."""


def _validate_envelope(entry: MemoryEntry) -> list[str]:
    """Universal, type-agnostic checks applied to every memory entry envelope."""
    problems: list[str] = []
    if not entry.namespace:
        problems.append("namespace must be non-empty")
    if not entry.key:
        problems.append("key must be non-empty")
    if not entry.entry_type:
        problems.append("entry_type must be non-empty")
    if not (0.0 <= entry.confidence <= 1.0):
        problems.append(f"confidence {entry.confidence} out of range [0.0, 1.0]")
    if entry.ttl_s is not None and entry.ttl_s < 0:
        problems.append(f"ttl_s {entry.ttl_s} must be >= 0")
    if not isinstance(entry.sensitivity, Sensitivity):
        problems.append(f"sensitivity {entry.sensitivity!r} is not a valid Sensitivity")
    if entry.schema_version < 1:
        problems.append(f"schema_version {entry.schema_version} must be >= 1")
    return problems


class MemoryStore(ABC):
    """Abstract contract-enforcing memory store."""

    def __init__(self, registry: ContractRegistry, clock) -> None:
        self._registry = registry
        self._clock = clock
        self._audit: list[AuditEntry] = []
        self._audit_seq = 0

    def audit_log(self) -> list[AuditEntry]:
        return list(self._audit)

    def _record_audit(self, operation: str, namespace: str, key: str, success: bool, detail: str) -> None:
        self._audit_seq += 1
        self._audit.append(
            AuditEntry(
                seq=self._audit_seq,
                timestamp=self._clock.now(),
                operation=operation,
                namespace=namespace,
                key=key,
                success=success,
                detail=detail,
            )
        )

    def _validate_or_raise(self, entry: MemoryEntry, operation: str = "validate") -> None:
        envelope_problems = _validate_envelope(entry)
        if envelope_problems:
            self._record_audit(operation, entry.namespace, entry.key, False, "; ".join(envelope_problems))
            raise EnvelopeValidationError("; ".join(envelope_problems))
        contract = self._registry.get_contract(entry.entry_type, entry.schema_version)
        result = contract.validate(entry.value)
        if not result.ok:
            self._record_audit(
                operation,
                entry.namespace,
                entry.key,
                False,
                "; ".join(f"{i.field}:{i.code}" for i in result.issues),
            )
            raise ContractViolation(result)

    @abstractmethod
    def put(self, entry: MemoryEntry, expected_version: int | None = None) -> MemoryEntry: ...

    @abstractmethod
    def get(self, namespace: str, key: str) -> MemoryEntry | None: ...

    @abstractmethod
    def soft_delete(self, namespace: str, key: str, expected_version: int) -> MemoryEntry: ...

    @abstractmethod
    def purge_expired(self) -> list[str]: ...

    @abstractmethod
    def query(
        self,
        namespace: str | None = None,
        tags: set[str] | None = None,
        entry_type: str | None = None,
        include_tombstoned: bool = False,
    ) -> list[MemoryEntry]: ...

    @abstractmethod
    def migrate_entry(self, namespace: str, key: str, target_version: int) -> MemoryEntry: ...


class InMemoryMemoryStore(MemoryStore):
    """Pure in-memory (dict-backed) contract-enforcing memory store."""

    def __init__(self, registry: ContractRegistry, clock) -> None:
        super().__init__(registry, clock)
        self._data: dict[tuple[str, str], MemoryEntry] = {}

    def put(self, entry: MemoryEntry, expected_version: int | None = None) -> MemoryEntry:
        self._validate_or_raise(entry, operation="put")

        existing = self._data.get((entry.namespace, entry.key))
        current_version = existing.version if existing is not None else 0
        if expected_version is not None and expected_version != current_version:
            self._record_audit(
                "put", entry.namespace, entry.key, False,
                f"version_conflict expected={expected_version} actual={current_version}",
            )
            raise VersionConflict(entry.namespace, entry.key, expected_version, current_version)

        now = self._clock.now()
        new_version = current_version + 1
        stored = replace(
            entry,
            created_at=existing.created_at if existing is not None and not existing.tombstoned else now,
            updated_at=now,
            version=new_version,
            tombstoned=False,
        )
        self._data[(entry.namespace, entry.key)] = stored
        self._record_audit("put", entry.namespace, entry.key, True, f"version={new_version}")
        return stored

    def get(self, namespace: str, key: str) -> MemoryEntry | None:
        entry = self._data.get((namespace, key))
        if entry is None:
            self._record_audit("get", namespace, key, False, "not_found")
            return None
        if entry.tombstoned:
            self._record_audit("get", namespace, key, False, "tombstoned")
            return None
        if entry.is_expired(self._clock.now()):
            self._record_audit("get", namespace, key, False, "expired")
            return None
        # re-validate on read: a record must still satisfy its contract
        self._validate_or_raise(entry, operation="get")
        self._record_audit("get", namespace, key, True, f"version={entry.version}")
        return entry

    def soft_delete(self, namespace: str, key: str, expected_version: int) -> MemoryEntry:
        existing = self._data.get((namespace, key))
        if existing is None:
            raise VersionConflict(namespace, key, expected_version, None)
        if existing.version != expected_version:
            raise VersionConflict(namespace, key, expected_version, existing.version)
        tombstone = replace(existing, tombstoned=True, updated_at=self._clock.now(), version=existing.version + 1)
        self._data[(namespace, key)] = tombstone
        self._record_audit("soft_delete", namespace, key, True, f"version={tombstone.version}")
        return tombstone

    def purge_expired(self) -> list[str]:
        now = self._clock.now()
        purged: list[str] = []
        for k, entry in list(self._data.items()):
            if entry.is_expired(now):
                del self._data[k]
                purged.append(f"{k[0]}/{k[1]}")
                self._record_audit("purge", k[0], k[1], True, "expired")
        return purged

    def query(
        self,
        namespace: str | None = None,
        tags: set[str] | None = None,
        entry_type: str | None = None,
        include_tombstoned: bool = False,
    ) -> list[MemoryEntry]:
        now = self._clock.now()
        results = []
        for entry in self._data.values():
            if namespace is not None and entry.namespace != namespace:
                continue
            if entry_type is not None and entry.entry_type != entry_type:
                continue
            if tags is not None and not tags.issubset(entry.tags):
                continue
            if not include_tombstoned and entry.tombstoned:
                continue
            if entry.is_expired(now) and not include_tombstoned:
                continue
            results.append(entry)
        return results

    def migrate_entry(self, namespace: str, key: str, target_version: int) -> MemoryEntry:
        existing = self._data.get((namespace, key))
        if existing is None:
            raise KeyError(f"no entry at {namespace}/{key}")
        migrated_value = self._registry.migrate(
            existing.entry_type, existing.value, existing.schema_version, target_version
        )
        migrated = replace(
            existing,
            value=migrated_value,
            schema_version=target_version,
            updated_at=self._clock.now(),
            version=existing.version + 1,
        )
        self._validate_or_raise(migrated)
        self._data[(namespace, key)] = migrated
        self._record_audit("migrate", namespace, key, True, f"-> v{target_version}")
        return migrated


class JsonFileMemoryStore(InMemoryMemoryStore):
    """JSON-file-backed contract-enforcing memory store.

    Loads existing state from `path` on construction (if present) and
    writes the full store back to `path` after every mutating operation.
    This keeps the implementation simple and crash-consistent (each write
    is a full, self-contained snapshot) at the cost of O(n) IO per write,
    which is acceptable for the scale this project targets.
    """

    def __init__(self, registry: ContractRegistry, clock, path: str) -> None:
        super().__init__(registry, clock)
        self._path = path
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self._path):
            return
        with open(self._path, encoding="utf-8") as f:
            raw = json.load(f)
        for item in raw.get("entries", []):
            entry = MemoryEntry.from_json_dict(item)
            self._data[(entry.namespace, entry.key)] = entry
        self._audit_seq = raw.get("audit_seq", 0)

    def _persist(self) -> None:
        payload = {
            "entries": [e.to_json_dict() for e in self._data.values()],
            "audit_seq": self._audit_seq,
        }
        tmp_path = self._path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True)
        os.replace(tmp_path, self._path)

    def put(self, entry: MemoryEntry, expected_version: int | None = None) -> MemoryEntry:
        result = super().put(entry, expected_version)
        self._persist()
        return result

    def soft_delete(self, namespace: str, key: str, expected_version: int) -> MemoryEntry:
        result = super().soft_delete(namespace, key, expected_version)
        self._persist()
        return result

    def purge_expired(self) -> list[str]:
        result = super().purge_expired()
        if result:
            self._persist()
        return result

    def migrate_entry(self, namespace: str, key: str, target_version: int) -> MemoryEntry:
        result = super().migrate_entry(namespace, key, target_version)
        self._persist()
        return result
