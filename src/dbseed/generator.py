"""Deterministic, constraint-aware data generation.

The generator walks tables in dependency order and fills each row column by
column.  Every table gets its own random source derived from ``seed`` and the
table name, so the values of one table do not depend on how many rows other
tables have.  Generated data always satisfies:

* primary keys are unique (and ``auto_increment`` keys are 1..N),
* ``unique`` columns do not repeat non-NULL values,
* foreign keys point at rows that exist in the parent table,
* values stay inside the declared type parameters (range, length, enum, date).
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from dbseed.errors import GenerationError
from dbseed.graph import table_order
from dbseed.schema import Column, Schema, Table

DEFAULT_SEED = 0
MAX_UNIQUE_ATTEMPTS = 100

_CONSONANTS = "bcdfghjklmnprstvwz"
_VOWELS = "aeiou"


@dataclass(frozen=True)
class GeneratedTable:
    """The rows generated for one table, in column definition order."""

    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]

    def __len__(self) -> int:
        return len(self.rows)

    def column_values(self, column: str) -> list[Any]:
        """Return all values of ``column`` (in row order)."""
        try:
            index = self.columns.index(column)
        except ValueError:
            raise KeyError(column) from None
        return [row[index] for row in self.rows]


@dataclass(frozen=True)
class Dataset:
    """All generated tables, keyed by name, in generation order."""

    tables: Mapping[str, GeneratedTable]
    seed: int

    @property
    def table_names(self) -> list[str]:
        return list(self.tables)

    @property
    def total_rows(self) -> int:
        return sum(len(table) for table in self.tables.values())

    def table(self, name: str) -> GeneratedTable:
        try:
            return self.tables[name]
        except KeyError:
            raise GenerationError(f"unknown table '{name}'") from None


def resolve_row_counts(schema: Schema, rows: Mapping[str, int] | None = None) -> dict[str, int]:
    """Combine schema ``rows`` with explicit overrides and validate them."""
    overrides = dict(rows or {})
    unknown = sorted(set(overrides) - set(schema.tables))
    if unknown:
        raise GenerationError(
            f"unknown table(s) in row overrides: {', '.join(unknown)} "
            f"(tables in schema: {', '.join(schema.tables)})"
        )
    counts: dict[str, int] = {}
    for name, table in schema.tables.items():
        count = overrides.get(name, table.rows)
        if count is None:
            raise GenerationError(
                f"row count for table '{name}' is not set; "
                "add 'rows' to the table in the schema or pass TABLE=COUNT"
            )
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise GenerationError(
                f"row count for table '{name}' must be a positive integer, got {count!r}"
            )
        counts[name] = count
    return counts


def _random_decimal(column: Column, rng: random.Random) -> Decimal:
    quantum = Decimal(1).scaleb(-column.precision)
    low = Decimal(str(column.min))
    high = Decimal(str(column.max))
    steps = int((high - low) / quantum)
    if steps < 0:
        steps = 0
    value = (low + quantum * rng.randint(0, steps)).quantize(quantum, rounding=ROUND_HALF_UP)
    return max(low, min(high, value))


def _random_word(rng: random.Random, max_length: int | None) -> str:
    syllables = rng.randint(1, 3)
    letters: list[str] = []
    for _ in range(syllables):
        letters.append(rng.choice(_CONSONANTS))
        letters.append(rng.choice(_VOWELS))
    limit = 12 if max_length is None else max_length
    return "".join(letters)[:limit]


def random_value(column: Column, rng: random.Random) -> Any:
    """Generate one value for a non-key column, honouring its type parameters."""
    kind = column.type
    if kind in ("integer", "bigint"):
        return rng.randint(column.min, column.max)
    if kind == "decimal":
        return _random_decimal(column, rng)
    if kind == "float":
        return round(rng.uniform(column.min, column.max), 4)
    if kind == "boolean":
        return rng.choice((True, False))
    if kind == "varchar":
        return _random_word(rng, column.length)
    if kind == "text":
        return " ".join(_random_word(rng, None) for _ in range(rng.randint(3, 6)))
    if kind == "date":
        span = (column.max - column.min).days
        return column.min + timedelta(days=rng.randint(0, span))
    if kind == "datetime":
        span_seconds = int((column.max - column.min).total_seconds())
        return column.min + timedelta(seconds=rng.randint(0, span_seconds))
    if kind == "enum":
        return rng.choice(column.values)
    raise GenerationError(f"unsupported column type '{kind}'")


class _Generator:
    def __init__(
        self,
        schema: Schema,
        seed: int,
        row_counts: Mapping[str, int],
        null_ratio: float,
    ) -> None:
        self.schema = schema
        self.seed = seed
        self.row_counts = row_counts
        self.null_ratio = null_ratio
        self.tables: dict[str, GeneratedTable] = {}

    def run(self) -> Dataset:
        for name in table_order(self.schema):
            self.tables[name] = self._generate_table(self.schema.tables[name])
        return Dataset(tables=self.tables, seed=self.seed)

    # -- values ------------------------------------------------------------
    def _foreign_key_value(
        self, column: Column, table: Table, earlier_rows: list[tuple[Any, ...]], rng: random.Random
    ) -> Any:
        fk = column.foreign_key
        assert fk is not None
        if fk.table == table.name:
            # A self reference may only point at rows generated earlier in
            # this table, which keeps the hierarchy acyclic.
            index = table.column_index(fk.column)
            pool = [row[index] for row in earlier_rows if row[index] is not None]
        else:
            parent = self.tables[fk.table]
            pool = [value for value in parent.column_values(fk.column) if value is not None]
        if not pool:
            if column.nullable:
                return None
            raise GenerationError(
                f"table '{table.name}', column '{column.name}': "
                f"no parent value available for foreign key '{fk.table}.{fk.column}'"
            )
        return rng.choice(pool)

    def _value_for(
        self,
        column: Column,
        table: Table,
        row_index: int,
        earlier_rows: list[tuple[Any, ...]],
        rng: random.Random,
    ) -> Any:
        if column.auto_increment:
            return row_index + 1
        if column.nullable and self.null_ratio > 0 and rng.random() < self.null_ratio:
            return None
        if column.foreign_key is not None:
            return self._foreign_key_value(column, table, earlier_rows, rng)
        return random_value(column, rng)

    # -- tables ------------------------------------------------------------
    def _generate_table(self, table: Table) -> GeneratedTable:
        rng = random.Random(f"{self.seed}:{table.name}")
        num_rows = self.row_counts[table.name]
        indexes = {column.name: index for index, column in enumerate(table.columns)}
        pk_indexes = [indexes[name] for name in table.primary_key]
        unique_columns = list(table.unique_columns)
        seen_pk: set[tuple[Any, ...]] = set()
        seen_unique: dict[str, set[Any]] = {column.name: set() for column in unique_columns}
        rows: list[tuple[Any, ...]] = []

        for row_index in range(num_rows):
            for _ in range(MAX_UNIQUE_ATTEMPTS):
                values = tuple(
                    self._value_for(column, table, row_index, rows, rng) for column in table.columns
                )
                pk_key = tuple(values[index] for index in pk_indexes)
                if pk_key in seen_pk:
                    continue
                duplicate = any(
                    values[indexes[column.name]] is not None
                    and values[indexes[column.name]] in seen_unique[column.name]
                    for column in unique_columns
                )
                if duplicate:
                    continue
                break
            else:
                constraints = [*table.primary_key, *(c.name for c in unique_columns)]
                raise GenerationError(
                    f"table '{table.name}': could not satisfy the key / unique constraints on "
                    f"{', '.join(constraints)} after {MAX_UNIQUE_ATTEMPTS} attempts; "
                    f"the value domain is too small for {num_rows} rows"
                )
            seen_pk.add(pk_key)
            for column in unique_columns:
                value = values[indexes[column.name]]
                if value is not None:
                    seen_unique[column.name].add(value)
            rows.append(values)

        return GeneratedTable(name=table.name, columns=table.column_names, rows=tuple(rows))


def generate_dataset(
    schema: Schema,
    *,
    seed: int | None = None,
    rows: Mapping[str, int] | None = None,
    null_ratio: float = 0.0,
) -> Dataset:
    """Generate a complete :class:`Dataset` for ``schema``.

    Args:
        schema: validated schema.
        seed: random seed; falls back to ``schema.seed`` and then to
            :data:`DEFAULT_SEED`, so the same inputs always give the same data.
        rows: optional ``{table: count}`` overrides for the schema ``rows``.
        null_ratio: probability in ``[0, 1]`` that a nullable column is NULL.

    Raises:
        GenerationError: invalid seed / row count / null ratio, or constraints
            that cannot be satisfied (for example a unique column whose domain
            is smaller than the requested number of rows).
        SchemaError: the foreign keys contain a cycle.
    """
    if seed is None:
        seed = schema.seed if schema.seed is not None else DEFAULT_SEED
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise GenerationError(f"seed must be an integer, got {seed!r}")
    if (
        isinstance(null_ratio, bool)
        or not isinstance(null_ratio, int | float)
        or not 0.0 <= float(null_ratio) <= 1.0
    ):
        raise GenerationError(f"null_ratio must be between 0 and 1, got {null_ratio!r}")
    row_counts = resolve_row_counts(schema, rows)
    return _Generator(schema, seed, row_counts, float(null_ratio)).run()
