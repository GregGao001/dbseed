"""End-to-end check: generated SQL really loads into a relational database.

The statements produced by dbseed are executed against an in-memory SQLite
database with ``PRAGMA foreign_keys = ON``.  SQLite then enforces primary
keys, unique constraints, NOT NULL and foreign keys, so a successful run
proves the generated data is internally consistent.
"""

from __future__ import annotations

import sqlite3
from importlib import resources

import pytest

from dbseed.exporters import render_inserts
from dbseed.generator import generate_dataset
from dbseed.graph import table_order
from dbseed.schema import Schema, parse_schema, parse_yaml

SQL_TYPES = {
    "integer": "INTEGER",
    "bigint": "INTEGER",
    "decimal": "NUMERIC",
    "float": "REAL",
    "boolean": "INTEGER",
    "varchar": "TEXT",
    "text": "TEXT",
    "date": "TEXT",
    "datetime": "TEXT",
    "enum": "TEXT",
}


def library_schema() -> Schema:
    text = (
        resources.files("dbseed").joinpath("templates", "library.yaml").read_text(encoding="utf-8")
    )
    return parse_yaml(text)


def create_tables(conn: sqlite3.Connection, schema: Schema) -> None:
    """Build a minimal SQLite schema that mirrors the dbseed schema."""
    for name in table_order(schema):
        table = schema.tables[name]
        definitions: list[str] = []
        for column in table.columns:
            parts = [f'"{column.name}"', SQL_TYPES[column.type]]
            if column.primary_key and len(table.primary_key) == 1:
                parts.append("PRIMARY KEY")
            if column.unique:
                parts.append("UNIQUE")
            if not column.nullable:
                parts.append("NOT NULL")
            definitions.append(" ".join(parts))
        if len(table.primary_key) > 1:
            key = ", ".join(f'"{column}"' for column in table.primary_key)
            definitions.append(f"PRIMARY KEY ({key})")
        for column in table.columns:
            if column.foreign_key is not None:
                definitions.append(
                    f'FOREIGN KEY ("{column.name}") REFERENCES '
                    f'"{column.foreign_key.table}" ("{column.foreign_key.column}")'
                )
        conn.execute(f'CREATE TABLE "{name}" ({", ".join(definitions)})')


_OPEN_CONNECTIONS: list[sqlite3.Connection] = []


@pytest.fixture(autouse=True)
def _close_connections():
    yield
    while _OPEN_CONNECTIONS:
        _OPEN_CONNECTIONS.pop().close()


def load_into_sqlite(schema: Schema, sql: str) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    _OPEN_CONNECTIONS.append(conn)
    conn.execute("PRAGMA foreign_keys = ON")
    create_tables(conn, schema)
    conn.executescript(sql)
    return conn


def row_counts(conn: sqlite3.Connection, schema: Schema) -> dict[str, int]:
    return {
        name: conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in schema.tables
    }


def test_library_template_loads_into_sqlite():
    schema = library_schema()
    dataset = generate_dataset(schema, seed=2024)
    sql = render_inserts(dataset, transaction=True)

    conn = load_into_sqlite(schema, sql)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert row_counts(conn, schema) == {name: len(table) for name, table in dataset.tables.items()}


@pytest.mark.parametrize("seed", [0, 1, 42, 9999])
def test_different_seeds_stay_consistent(seed):
    schema = library_schema()
    dataset = generate_dataset(schema, seed=seed, null_ratio=0.3)
    sql = render_inserts(dataset)
    conn = load_into_sqlite(schema, sql)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_self_reference_and_lookup_values_in_database():
    schema = library_schema()
    dataset = generate_dataset(schema, seed=2024)
    conn = load_into_sqlite(schema, render_inserts(dataset))
    first_parent = conn.execute('SELECT "parent_id" FROM "categories" WHERE "id" = 1').fetchone()[0]
    assert first_parent is None
    # Every book points at an existing category.
    orphans = conn.execute(
        'SELECT COUNT(*) FROM "books" b LEFT JOIN "categories" c ON b."category_id" = c."id" '
        'WHERE c."id" IS NULL'
    ).fetchone()[0]
    assert orphans == 0


def test_rich_schema_with_composite_key_and_all_types_loads():
    schema = parse_schema(
        {
            "tables": {
                "warehouses": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "code": {"type": "varchar", "length": 6, "unique": True, "not_null": True},
                        "is_active": {"type": "boolean", "not_null": True},
                    },
                },
                "products": {
                    "rows": 8,
                    "columns": {
                        "id": {"type": "bigint", "primary_key": True, "auto_increment": True},
                        "name": {"type": "varchar", "length": 12, "not_null": True},
                        "description": {"type": "text"},
                        "price": {"type": "decimal", "min": 0.5, "max": 99.99, "precision": 2},
                        "weight": {"type": "float", "min": 0.1, "max": 10.5},
                        "launched_on": {"type": "date", "min": "2020-01-01", "max": "2025-12-31"},
                        "updated_at": {"type": "datetime", "nullable": True},
                        "state": {
                            "type": "enum",
                            "values": ["draft", "active", "archived"],
                            "not_null": True,
                        },
                    },
                },
                "stock": {
                    "rows": 12,
                    "primary_key": ["warehouse_id", "product_id"],
                    "columns": {
                        "warehouse_id": {
                            "type": "integer",
                            "not_null": True,
                            "foreign_key": {"table": "warehouses", "column": "id"},
                        },
                        "product_id": {
                            "type": "bigint",
                            "not_null": True,
                            "foreign_key": {"table": "products", "column": "id"},
                        },
                        "quantity": {"type": "integer", "min": 0, "max": 500, "not_null": True},
                        "checked_at": {"type": "datetime", "not_null": True},
                    },
                },
            }
        }
    )
    dataset = generate_dataset(schema, seed=5, null_ratio=0.2)
    conn = load_into_sqlite(schema, render_inserts(dataset, dialect="sqlite"))
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert row_counts(conn, schema) == {"warehouses": 3, "products": 8, "stock": 12}
    # Composite key rows are unique in the database as well.
    distinct_pairs = conn.execute(
        'SELECT COUNT(*) FROM (SELECT DISTINCT "warehouse_id", "product_id" FROM "stock")'
    ).fetchone()[0]
    assert distinct_pairs == 12


def test_null_ratio_one_still_loads_with_foreign_keys_enabled():
    schema = library_schema()
    dataset = generate_dataset(schema, seed=3, null_ratio=1.0)
    conn = load_into_sqlite(schema, render_inserts(dataset))
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute('SELECT COUNT(*) FROM "books"').fetchone()[0] == 30
