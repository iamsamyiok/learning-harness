"""Tests for the contract-enforced memory layer: schema validation rejection,
version migration, optimistic-concurrency conflicts, TTL expiry, soft delete,
namespace/tag queries, and the audit log -- against both the in-memory and
JSON-file-backed implementations.
"""

import os
import tempfile
import unittest

from learning_harness.harness.quick_agent124.contracts import (
    Contract,
    ContractRegistry,
    ContractViolation,
    FieldSpec,
    MigrationError,
    VersionConflict,
)
from learning_harness.harness.quick_agent124.memory import InMemoryMemoryStore, JsonFileMemoryStore, MemoryEntry
from learning_harness.harness.quick_agent124.models import Sensitivity
from learning_harness.harness.quick_agent124.pipeline import register_default_contracts
from learning_harness.harness.quick_agent124.scheduler import ManualClock


def build_registry():
    registry = ContractRegistry()
    registry.register(
        Contract(
            entry_type="profile",
            schema_version=1,
            fields={
                "name": FieldSpec("name", required=True, type=str, regex=r"[A-Za-z ]+"),
                "age": FieldSpec("age", required=True, type=int, min_value=0, max_value=150),
                "role": FieldSpec("role", required=True, type=str, enum={"admin", "user"}),
            },
        )
    )
    registry.register(
        Contract(
            entry_type="profile",
            schema_version=2,
            fields={
                "name": FieldSpec("name", required=True, type=str, regex=r"[A-Za-z ]+"),
                "age": FieldSpec("age", required=True, type=int, min_value=0, max_value=150),
                "role": FieldSpec("role", required=True, type=str, enum={"admin", "user"}),
                "active": FieldSpec("active", required=True, type=bool),
            },
        )
    )
    registry.register_migration("profile", 1, lambda p: {**p, "active": True})
    register_default_contracts(registry)
    return registry


def make_entry(key, value, schema_version=1, ttl_s=None, tags=frozenset(), created_at=0.0, updated_at=0.0):
    return MemoryEntry(
        namespace="people",
        key=key,
        entry_type="profile",
        schema_version=schema_version,
        value=value,
        provenance="unit-test",
        confidence=0.9,
        created_at=created_at,
        updated_at=updated_at,
        ttl_s=ttl_s,
        sensitivity=Sensitivity.INTERNAL,
        tags=tags,
    )


class ContractValidationTest(unittest.TestCase):
    def setUp(self):
        self.registry = build_registry()
        self.clock = ManualClock(0.0)
        self.store = InMemoryMemoryStore(self.registry, self.clock)

    def test_valid_entry_is_accepted(self):
        entry = make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"})
        stored = self.store.put(entry)
        self.assertEqual(stored.version, 1)

    def test_missing_required_field_is_rejected(self):
        entry = make_entry("bob", {"name": "Bob", "role": "user"})  # missing age
        with self.assertRaises(ContractViolation) as ctx:
            self.store.put(entry)
        codes = {i.code for i in ctx.exception.result.issues}
        self.assertIn("required", codes)

    def test_wrong_type_is_rejected(self):
        entry = make_entry("carol", {"name": "Carol", "age": "thirty", "role": "user"})
        with self.assertRaises(ContractViolation) as ctx:
            self.store.put(entry)
        self.assertTrue(any(i.code == "type" for i in ctx.exception.result.issues))

    def test_enum_violation_is_rejected(self):
        entry = make_entry("dave", {"name": "Dave", "age": 40, "role": "superadmin"})
        with self.assertRaises(ContractViolation) as ctx:
            self.store.put(entry)
        self.assertTrue(any(i.code == "enum" for i in ctx.exception.result.issues))

    def test_range_violation_is_rejected(self):
        entry = make_entry("eve", {"name": "Eve", "age": 999, "role": "user"})
        with self.assertRaises(ContractViolation) as ctx:
            self.store.put(entry)
        self.assertTrue(any(i.code == "range" for i in ctx.exception.result.issues))

    def test_regex_violation_is_rejected(self):
        entry = make_entry("frank", {"name": "Frank123", "age": 20, "role": "user"})
        with self.assertRaises(ContractViolation) as ctx:
            self.store.put(entry)
        self.assertTrue(any(i.code == "regex" for i in ctx.exception.result.issues))

    def test_cross_field_rule_on_execution_result(self):
        entry = MemoryEntry(
            namespace="execution",
            key="x1",
            entry_type="execution_result",
            schema_version=1,
            value={
                "task_id": "t1", "target_id": "A", "attempt": 0,
                "success": True, "duration_s": 0.1, "tokens_used": 5, "error": "oops",
            },
            provenance="test",
            confidence=1.0,
            created_at=0.0,
            updated_at=0.0,
        )
        with self.assertRaises(ContractViolation) as ctx:
            self.store.put(entry)
        self.assertTrue(any(i.code == "cross_field" for i in ctx.exception.result.issues))

    def test_envelope_confidence_out_of_range_rejected(self):
        entry = make_entry("gina", {"name": "Gina", "age": 20, "role": "user"})
        entry.confidence = 1.5
        from learning_harness.harness.quick_agent124.memory import EnvelopeValidationError

        with self.assertRaises(EnvelopeValidationError):
            self.store.put(entry)


class OptimisticConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.registry = build_registry()
        self.clock = ManualClock(0.0)
        self.store = InMemoryMemoryStore(self.registry, self.clock)

    def test_update_with_correct_expected_version_succeeds(self):
        entry = make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"})
        v1 = self.store.put(entry)
        self.assertEqual(v1.version, 1)
        v2 = self.store.put(make_entry("alice", {"name": "Alice", "age": 31, "role": "admin"}), expected_version=1)
        self.assertEqual(v2.version, 2)
        self.assertEqual(v2.value["age"], 31)

    def test_update_with_stale_expected_version_conflicts(self):
        entry = make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"})
        self.store.put(entry)
        with self.assertRaises(VersionConflict):
            self.store.put(make_entry("alice", {"name": "Alice", "age": 99, "role": "admin"}), expected_version=0)

    def test_create_requires_expected_version_zero_or_none(self):
        with self.assertRaises(VersionConflict):
            self.store.put(make_entry("new", {"name": "New", "age": 1, "role": "user"}), expected_version=5)


class SoftDeleteAndTtlTest(unittest.TestCase):
    def setUp(self):
        self.registry = build_registry()
        self.clock = ManualClock(0.0)
        self.store = InMemoryMemoryStore(self.registry, self.clock)

    def test_soft_delete_then_get_returns_none(self):
        self.store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}))
        self.store.soft_delete("people", "alice", expected_version=1)
        self.assertIsNone(self.store.get("people", "alice"))

    def test_soft_delete_wrong_version_conflicts(self):
        self.store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}))
        with self.assertRaises(VersionConflict):
            self.store.soft_delete("people", "alice", expected_version=99)

    def test_ttl_expiry_hides_entry_and_purge_removes_it(self):
        self.store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}, ttl_s=10.0))
        self.clock.advance(5.0)
        self.assertIsNotNone(self.store.get("people", "alice"))
        self.clock.advance(6.0)  # total 11s > ttl 10s
        self.assertIsNone(self.store.get("people", "alice"))
        purged = self.store.purge_expired()
        self.assertEqual(purged, ["people/alice"])

    def test_query_by_namespace_and_tags(self):
        self.store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}, tags=frozenset({"vip"})))
        self.store.put(make_entry("bob", {"name": "Bob", "age": 25, "role": "user"}, tags=frozenset({"trial"})))
        vip_only = self.store.query(namespace="people", tags={"vip"})
        self.assertEqual([e.key for e in vip_only], ["alice"])
        all_people = self.store.query(namespace="people")
        self.assertEqual(len(all_people), 2)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.registry = build_registry()
        self.clock = ManualClock(0.0)
        self.store = InMemoryMemoryStore(self.registry, self.clock)

    def test_migrate_v1_to_v2_adds_default_field(self):
        self.store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}, schema_version=1))
        migrated = self.store.migrate_entry("people", "alice", target_version=2)
        self.assertEqual(migrated.schema_version, 2)
        self.assertEqual(migrated.value["active"], True)
        fetched = self.store.get("people", "alice")
        self.assertEqual(fetched.schema_version, 2)

    def test_migration_missing_path_raises(self):
        self.store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}, schema_version=1))
        with self.assertRaises(MigrationError):
            self.store.migrate_entry("people", "alice", target_version=9)


class AuditLogTest(unittest.TestCase):
    def test_audit_log_records_success_and_failure(self):
        registry = build_registry()
        clock = ManualClock(0.0)
        store = InMemoryMemoryStore(registry, clock)
        store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}))
        try:
            store.put(make_entry("bob", {"name": "Bob", "age": "bad", "role": "user"}))
        except ContractViolation:
            pass
        ops = {a.operation for a in store.audit_log()}
        self.assertIn("put", ops)
        successes = [a for a in store.audit_log() if a.operation == "put" and a.success]
        failures = [a for a in store.audit_log() if a.operation == "put" and not a.success]
        self.assertTrue(len(successes) >= 1)
        self.assertTrue(len(failures) >= 1)


class JsonFileMemoryStoreTest(unittest.TestCase):
    def test_persists_and_reloads_from_disk(self):
        registry = build_registry()
        clock = ManualClock(0.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mem.json")
            store1 = JsonFileMemoryStore(registry, clock, path)
            store1.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}))
            self.assertTrue(os.path.exists(path))

            store2 = JsonFileMemoryStore(registry, clock, path)
            fetched = store2.get("people", "alice")
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.value["name"], "Alice")
            self.assertEqual(fetched.version, 1)

    def test_rejects_invalid_write_without_corrupting_file(self):
        registry = build_registry()
        clock = ManualClock(0.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mem.json")
            store = JsonFileMemoryStore(registry, clock, path)
            store.put(make_entry("alice", {"name": "Alice", "age": 30, "role": "admin"}))
            with self.assertRaises(ContractViolation):
                store.put(make_entry("bob", {"name": "Bob", "age": "bad", "role": "user"}))
            store2 = JsonFileMemoryStore(registry, clock, path)
            self.assertIsNone(store2.get("people", "bob"))
            self.assertIsNotNone(store2.get("people", "alice"))


if __name__ == "__main__":
    unittest.main()
