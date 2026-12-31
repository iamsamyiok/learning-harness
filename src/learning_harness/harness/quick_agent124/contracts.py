"""Memory contracts: field/record schemas, validation, and version migration.

A Contract validates the *value* payload of a memory entry for a given
(entry_type, schema_version). Validation covers: required fields, type
checks, enum membership, numeric range, regex pattern, and cross-field
rules. Violations are returned as structured ValidationIssue objects (never
raised as bare exceptions during validate()) so callers can report precise,
machine-readable errors.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ValidationIssue:
    """One structured validation problem."""

    field: str
    code: str
    message: str


@dataclass
class ValidationResult:
    """Result of validating a payload against a Contract."""

    ok: bool
    issues: list[ValidationIssue] = field(default_factory=list)


class ContractViolation(Exception):
    """Raised when a write is rejected because it violates its contract."""

    def __init__(self, result: ValidationResult):
        self.result = result
        messages = "; ".join(f"{i.field}:{i.code}:{i.message}" for i in result.issues)
        super().__init__(f"contract violation: {messages}")


class VersionConflict(Exception):
    """Raised on optimistic-concurrency mismatch."""

    def __init__(self, namespace: str, key: str, expected: int | None, actual: int | None):
        self.namespace = namespace
        self.key = key
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"version conflict for {namespace}/{key}: expected={expected} actual={actual}"
        )


class MigrationError(Exception):
    """Raised when no migration path exists between two schema versions."""


@dataclass
class FieldSpec:
    """Validation rule for a single field within a contract."""

    name: str
    required: bool = True
    type: type | tuple[type, ...] = object
    enum: set[Any] | None = None
    min_value: float | None = None
    max_value: float | None = None
    regex: str | None = None
    nullable: bool = False

    def validate(self, present: bool, value: Any) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        if not present:
            if self.required:
                issues.append(
                    ValidationIssue(self.name, "required", f"field '{self.name}' is required")
                )
            return issues

        if value is None:
            if not self.nullable:
                issues.append(
                    ValidationIssue(self.name, "not_nullable", f"field '{self.name}' cannot be null")
                )
            return issues

        if self.type is not object and not isinstance(value, self.type):
            issues.append(
                ValidationIssue(
                    self.name,
                    "type",
                    f"field '{self.name}' expected type {self.type}, got {type(value).__name__}",
                )
            )
            return issues  # further checks assume correct type

        if self.enum is not None and value not in self.enum:
            issues.append(
                ValidationIssue(
                    self.name, "enum", f"field '{self.name}' value {value!r} not in {sorted(map(str, self.enum))}"
                )
            )

        if self.min_value is not None and isinstance(value, (int, float)) and value < self.min_value:
            issues.append(
                ValidationIssue(
                    self.name, "range", f"field '{self.name}' value {value} < min {self.min_value}"
                )
            )

        if self.max_value is not None and isinstance(value, (int, float)) and value > self.max_value:
            issues.append(
                ValidationIssue(
                    self.name, "range", f"field '{self.name}' value {value} > max {self.max_value}"
                )
            )

        if self.regex is not None and isinstance(value, str) and not re.fullmatch(self.regex, value):
            issues.append(
                ValidationIssue(
                    self.name, "regex", f"field '{self.name}' value {value!r} does not match {self.regex!r}"
                )
            )

        return issues


CrossFieldRule = Callable[[dict[str, Any]], str | None]
"""A cross-field rule takes the full payload and returns an error message, or None if OK."""


@dataclass
class Contract:
    """A full schema contract for one (entry_type, schema_version)."""

    entry_type: str
    schema_version: int
    fields: dict[str, FieldSpec]
    cross_field_rules: list[CrossFieldRule] = field(default_factory=list)

    def validate(self, payload: dict[str, Any]) -> ValidationResult:
        issues: list[ValidationIssue] = []
        for name, spec in self.fields.items():
            present = name in payload
            issues.extend(spec.validate(present, payload.get(name)))

        unknown = set(payload.keys()) - set(self.fields.keys())
        for name in sorted(unknown):
            issues.append(ValidationIssue(name, "unknown_field", f"unexpected field '{name}'"))

        if not issues:  # cross-field rules only run once field-level checks pass
            for rule in self.cross_field_rules:
                message = rule(payload)
                if message:
                    issues.append(ValidationIssue("__cross__", "cross_field", message))

        return ValidationResult(ok=(len(issues) == 0), issues=issues)


Migration = Callable[[dict[str, Any]], dict[str, Any]]


class ContractRegistry:
    """Holds all known contracts (by entry_type + schema_version) and migrations."""

    def __init__(self) -> None:
        self._contracts: dict[str, dict[int, Contract]] = {}
        self._migrations: dict[str, dict[int, Migration]] = {}

    def register(self, contract: Contract) -> None:
        bucket = self._contracts.setdefault(contract.entry_type, {})
        bucket[contract.schema_version] = contract

    def register_migration(self, entry_type: str, from_version: int, fn: Migration) -> None:
        """Register a migration that upgrades a payload from from_version to from_version+1."""
        bucket = self._migrations.setdefault(entry_type, {})
        bucket[from_version] = fn

    def has_contract(self, entry_type: str, schema_version: int) -> bool:
        return entry_type in self._contracts and schema_version in self._contracts[entry_type]

    def get_contract(self, entry_type: str, schema_version: int) -> Contract:
        try:
            return self._contracts[entry_type][schema_version]
        except KeyError as exc:
            raise MigrationError(
                f"no contract registered for entry_type={entry_type!r} version={schema_version}"
            ) from exc

    def latest_version(self, entry_type: str) -> int:
        if entry_type not in self._contracts or not self._contracts[entry_type]:
            raise MigrationError(f"no contract registered for entry_type={entry_type!r}")
        return max(self._contracts[entry_type].keys())

    def migrate(
        self, entry_type: str, payload: dict[str, Any], from_version: int, to_version: int
    ) -> dict[str, Any]:
        """Apply the chain of registered migrations from_version -> to_version (inclusive path)."""
        if from_version == to_version:
            return dict(payload)
        if from_version > to_version:
            raise MigrationError(
                f"cannot downgrade {entry_type!r} from v{from_version} to v{to_version}"
            )
        current = dict(payload)
        version = from_version
        migrations = self._migrations.get(entry_type, {})
        while version < to_version:
            fn = migrations.get(version)
            if fn is None:
                raise MigrationError(
                    f"no migration registered for {entry_type!r} v{version} -> v{version + 1}"
                )
            current = fn(current)
            version += 1
        return current
