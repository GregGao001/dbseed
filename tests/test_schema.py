"""Tests for schema loading and validation."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime

import pytest

from dbseed.errors import SchemaError
from dbseed.schema import load_schema, parse_schema, parse_yaml


def minimal_doc() -> dict:
    return {
        "tables": {
            "users": {
                "rows": 5,
                "columns": {
                    "id": {"type": "int", "primary_key": True, "auto_increment": True},
                    "email": {"type": "varchar", "length": 32, "unique": True, "not_null": True},
                },
            }
        }
    }


def with_column(name: str, spec: dict) -> dict:
    doc = minimal_doc()
    doc["tables"]["users"]["columns"][name] = spec
    return doc


# --------------------------------------------------------------------------- happy paths


def test_parse_minimal_schema():
    schema = parse_schema(minimal_doc())
    assert schema.version == 1
    assert schema.seed is None
    assert schema.table_names == ["users"]

    users = schema.table("users")
    assert users.rows == 5
    assert users.primary_key == ("id",)
    assert users.column_names == ("id", "email")

    id_col = users.column("id")
    assert id_col.type == "integer"
    assert id_col.auto_increment is True
    assert id_col.primary_key is True
    assert id_col.nullable is False
    assert id_col.min == 1 and id_col.max == 1000
    assert [column.name for column in users.unique_columns] == ["email"]

    email = users.column("email")
    assert email.type == "varchar"
    assert email.length == 32
    assert email.unique is True
    assert email.not_null is True
    assert email.nullable is False


def test_column_defaults_and_nullability():
    schema = parse_schema(
        {
            "seed": 7,
            "tables": {
                "t": {
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "note": {"type": "text"},
                        "optional": {"type": "text", "nullable": True},
                    }
                }
            },
        }
    )
    assert schema.seed == 7
    table = schema.table("t")
    assert table.rows is None
    assert table.column("note").nullable is True
    assert table.column("optional").nullable is True
    assert table.column("id").nullable is False
    assert table.column("id").auto_increment is False


def test_type_aliases_are_normalised():
    schema = parse_schema(
        {
            "tables": {
                "t": {
                    "columns": {
                        "id": {"type": "INT", "primary_key": True},
                        "flag": {"type": "bool"},
                        "name": {"type": "str", "length": 10},
                        "created": {"type": "timestamp"},
                        "code": {"type": "char", "length": 4},
                    }
                }
            }
        }
    )
    cols = schema.table("t").columns
    assert [c.type for c in cols] == ["integer", "boolean", "varchar", "datetime", "varchar"]


def test_numeric_and_date_bounds_defaults():
    schema = parse_schema(
        {
            "tables": {
                "t": {
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "big": {"type": "bigint"},
                        "amount": {"type": "decimal", "min": 1.5, "max": 9.99, "precision": 2},
                        "ratio": {"type": "float"},
                        "day": {"type": "date"},
                        "moment": {
                            "type": "datetime",
                            "min": "2024-01-01",
                            "max": "2024-12-31 23:59:59",
                        },
                    }
                }
            }
        }
    )
    t = schema.table("t")
    assert (t.column("big").min, t.column("big").max) == (1, 1_000_000)
    amount = t.column("amount")
    assert (amount.min, amount.max, amount.precision) == (1.5, 9.99, 2)
    assert (t.column("ratio").min, t.column("ratio").max) == (0.0, 1000.0)
    day = t.column("day")
    assert day.min == date(2000, 1, 1) and day.max == date(2030, 12, 31)
    moment = t.column("moment")
    assert moment.min == datetime(2024, 1, 1) and moment.max == datetime(2024, 12, 31, 23, 59, 59)


def test_yaml_unquoted_dates_are_accepted():
    text = """
    tables:
      events:
        columns:
          id: {type: integer, primary_key: true}
          starts_at: {type: datetime, min: 2024-03-01, max: 2024-03-31 12:00:00}
          day: {type: date, min: 2024-03-01, max: 2024-03-31}
    """
    schema = parse_yaml(text)
    events = schema.table("events")
    assert events.column("starts_at").min == datetime(2024, 3, 1)
    assert events.column("starts_at").max == datetime(2024, 3, 31, 12, 0)
    assert events.column("day").max == date(2024, 3, 31)


def test_enum_column():
    schema = parse_schema(
        with_column("status", {"type": "enum", "values": ["new", "paid", "done"], "not_null": True})
    )
    status = schema.table("users").column("status")
    assert status.values == ("new", "paid", "done")
    assert status.min is None and status.max is None


def test_table_level_composite_primary_key():
    schema = parse_schema(
        {
            "tables": {
                "enrollments": {
                    "primary_key": ["student_id", "course_id"],
                    "columns": {
                        "student_id": {"type": "integer", "not_null": True},
                        "course_id": {"type": "integer", "not_null": True},
                        "grade": {"type": "decimal", "precision": 1},
                    },
                }
            }
        }
    )
    table = schema.table("enrollments")
    assert table.primary_key == ("student_id", "course_id")
    assert table.column("student_id").primary_key is True
    assert table.column("grade").primary_key is False


def test_multiple_column_level_primary_keys_form_composite_key():
    schema = parse_schema(
        {
            "tables": {
                "pairs": {
                    "columns": {
                        "a": {"type": "integer", "primary_key": True},
                        "b": {"type": "integer", "primary_key": True},
                        "c": {"type": "integer", "unique": True},
                    }
                }
            }
        }
    )
    table = schema.table("pairs")
    assert table.primary_key == ("a", "b")
    assert [c.name for c in table.unique_columns] == ["c"]
    assert table.column_index("b") == 1


def test_foreign_key_is_captured():
    schema = parse_schema(
        {
            "tables": {
                "users": {"columns": {"id": {"type": "integer", "primary_key": True}}},
                "posts": {
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "user_id": {
                            "type": "integer",
                            "not_null": True,
                            "foreign_key": {"table": "users", "column": "id"},
                        },
                    }
                },
            }
        }
    )
    fk = schema.table("posts").column("user_id").foreign_key
    assert fk is not None
    assert (fk.table, fk.column) == ("users", "id")


def test_foreign_key_to_unique_column_and_bigint_compatibility():
    schema = parse_schema(
        {
            "tables": {
                "accounts": {
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "code": {"type": "bigint", "unique": True},
                    }
                },
                "orders": {
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "account_code": {
                            "type": "integer",
                            "foreign_key": {"table": "accounts", "column": "code"},
                        },
                    }
                },
            }
        }
    )
    assert schema.table("orders").column("account_code").foreign_key is not None


# --------------------------------------------------------------------------- validation errors


@pytest.mark.parametrize(
    ("doc", "fragment"),
    [
        ({"tables": {}}, "'tables' must be a non-empty mapping"),
        ({}, "'tables' must be a non-empty mapping"),
        ({"tables": {"t": {"columns": {}}}}, "columns"),
        ({"version": 2, "tables": minimal_doc()["tables"]}, "'version' must be 1"),
        ({"seed": "abc", "tables": minimal_doc()["tables"]}, "'seed' must be an integer"),
        ({"extra": 1, "tables": minimal_doc()["tables"]}, "unknown top-level option"),
    ],
)
def test_top_level_errors(doc, fragment):
    with pytest.raises(SchemaError) as excinfo:
        parse_schema(doc)
    assert fragment in str(excinfo.value)


def test_non_mapping_schema_rejected():
    with pytest.raises(SchemaError, match="YAML mapping"):
        parse_schema(["not", "a", "mapping"])


@pytest.mark.parametrize(
    ("table_spec", "fragment"),
    [
        (
            {
                "columns": {"id": {"type": "int", "primary_key": True}, "x": {"type": "int"}},
                "unknown": 1,
            },
            "unknown option",
        ),
        (
            {"rows": 0, "columns": {"id": {"type": "int", "primary_key": True}}},
            "'rows' must be at least 1",
        ),
        (
            {"rows": "5", "columns": {"id": {"type": "int", "primary_key": True}}},
            "expected an integer",
        ),
        (
            {"rows": True, "columns": {"id": {"type": "int", "primary_key": True}}},
            "expected an integer",
        ),
        ({"columns": {"id": {"type": "int"}}}, "table must define a primary key"),
        ({"columns": "nope"}, "'columns' must be a non-empty mapping"),
        (
            {"primary_key": ["missing"], "columns": {"id": {"type": "int"}}},
            "unknown column 'missing'",
        ),
        ({"primary_key": [], "columns": {"id": {"type": "int"}}}, "non-empty list"),
        (
            {"primary_key": ["id", "id"], "columns": {"id": {"type": "int"}}},
            "duplicated column names",
        ),
    ],
)
def test_table_errors(table_spec, fragment):
    doc = {"tables": {"t": table_spec}}
    with pytest.raises(SchemaError) as excinfo:
        parse_schema(doc)
    assert fragment in str(excinfo.value)


@pytest.mark.parametrize("table_name", ["", 123, "1users", "bad name", "../users", "user-table"])
def test_invalid_table_name(table_name):
    doc = {"tables": {table_name: {"columns": {"id": {"type": "int", "primary_key": True}}}}}
    with pytest.raises(SchemaError, match="table names must be identifiers"):
        parse_schema(doc)


@pytest.mark.parametrize("column_name", ["", "1st", "first name", "a-b", "名字"])
def test_invalid_column_name(column_name):
    doc = {
        "tables": {
            "t": {
                "columns": {
                    "id": {"type": "int", "primary_key": True},
                    column_name: {"type": "text"},
                }
            }
        }
    }
    with pytest.raises(SchemaError, match="column names must be identifiers"):
        parse_schema(doc)


def test_table_definition_must_be_mapping():
    with pytest.raises(SchemaError, match="definition must be a mapping"):
        parse_schema({"tables": {"t": ["id"]}})


@pytest.mark.parametrize(
    ("spec", "fragment"),
    [
        ({}, "missing required option 'type'"),
        ({"type": "blob"}, "unsupported type 'blob'"),
        ({"type": 5}, "'type' must be a string"),
        ({"type": "integer", "weird": 1}, "unknown option"),
        ({"type": "integer", "primary_key": "yes"}, "'primary_key' must be true or false"),
        ({"type": "enum", "values": []}, "non-empty 'values' list"),
        ({"type": "enum"}, "requires a non-empty 'values' list"),
        ({"type": "enum", "values": [1, 2]}, "must be strings"),
        ({"type": "integer", "values": ["a"]}, "'values' is only allowed for 'enum'"),
        ({"type": "varchar", "length": 0}, "'length' must be at least 1"),
        ({"type": "varchar", "length": "8"}, "expected an integer"),
        ({"type": "integer", "length": 8}, "'length' is only allowed for 'varchar'"),
        ({"type": "integer", "precision": 2}, "'precision' is only allowed for 'decimal'"),
        ({"type": "decimal", "precision": -1}, "'precision' must be zero or positive"),
        ({"type": "integer", "min": 10, "max": 5}, "must not be greater than 'max'"),
        ({"type": "integer", "min": 1.5}, "expected an integer"),
        ({"type": "boolean", "min": 0}, "not supported for type 'boolean'"),
        ({"type": "varchar", "max": 10}, "not supported for type 'varchar'"),
        ({"type": "date", "min": "2024-13-01"}, "YYYY-MM-DD"),
        (
            {"type": "date", "min": "2024-02-01", "max": "2024-01-01"},
            "must not be greater than 'max'",
        ),
        ({"type": "datetime", "min": "yesterday"}, "expected a datetime"),
        ({"type": "datetime", "min": 5}, "expected a datetime"),
        ({"type": "foreign_key", "x": 1}, "unsupported type"),
        ({"type": "integer", "foreign_key": "users"}, "must be a mapping"),
        ({"type": "integer", "foreign_key": {"table": "users"}}, "requires non-empty string"),
        (
            {"type": "integer", "foreign_key": {"table": "users", "column": "id", "x": 1}},
            "unknown foreign_key option",
        ),
    ],
)
def test_column_errors(spec, fragment):
    doc = with_column("extra", spec)
    with pytest.raises(SchemaError) as excinfo:
        parse_schema(doc)
    assert fragment in str(excinfo.value)


def test_nullable_true_on_primary_key_is_rejected():
    doc = minimal_doc()
    doc["tables"]["users"]["columns"]["id"]["nullable"] = True
    with pytest.raises(SchemaError, match="primary key column cannot be nullable"):
        parse_schema(doc)


def test_not_null_and_nullable_false_are_equivalent():
    schema = parse_schema(with_column("a", {"type": "text", "nullable": False}))
    assert schema.table("users").column("a").not_null is True
    assert schema.table("users").column("a").nullable is False


def test_nullable_must_be_boolean():
    with pytest.raises(SchemaError, match="'nullable' must be true or false"):
        parse_schema(with_column("a", {"type": "text", "nullable": "sometimes"}))


def test_auto_increment_requires_primary_key():
    with pytest.raises(SchemaError, match="only allowed on a primary key column"):
        parse_schema(
            with_column(
                "seq",
                {"type": "integer", "auto_increment": True},
            )
        )


def test_auto_increment_requires_integer_type():
    with pytest.raises(SchemaError, match="requires an integer type"):
        parse_schema(
            with_column(
                "seq", {"type": "varchar", "length": 4, "primary_key": True, "auto_increment": True}
            )
        )


def test_auto_increment_rejected_in_composite_primary_key():
    doc = {
        "tables": {
            "t": {
                "primary_key": ["a", "b"],
                "columns": {
                    "a": {"type": "integer", "auto_increment": True},
                    "b": {"type": "integer"},
                },
            }
        }
    }
    with pytest.raises(SchemaError, match="composite primary key"):
        parse_schema(doc)


def test_primary_key_declared_twice_is_rejected():
    doc = {
        "tables": {
            "t": {
                "primary_key": ["a"],
                "columns": {"a": {"type": "integer", "primary_key": True}},
            }
        }
    }
    with pytest.raises(SchemaError, match="primary key is declared twice"):
        parse_schema(doc)


def test_datetime_bounds_with_missing_values_are_not_supported():
    with pytest.raises(SchemaError, match="timezone-aware"):
        parse_schema(with_column("when", {"type": "datetime", "min": "2024-01-01T00:00:00+08:00"}))


def test_yaml_datetime_with_timezone_is_rejected():
    text = """
    tables:
      t:
        columns:
          id: {type: integer, primary_key: true}
          at: {type: datetime, min: 2024-01-01 00:00:00+08:00}
    """
    with pytest.raises(SchemaError, match="timezone-aware"):
        parse_yaml(text)


def test_date_column_rejects_datetime_bound():
    with pytest.raises(SchemaError, match="expected a date"):
        parse_schema(with_column("day", {"type": "date", "min": "2024-01-01T10:00:00"}))


# --------------------------------------------------------------------------- foreign key validation


def fk_doc(
    target_column_spec: dict, source_column_spec: dict, target_pk: list[str] | None = None
) -> dict:
    target: dict = {"columns": target_column_spec}
    if target_pk is not None:
        target["primary_key"] = target_pk
    return {
        "tables": {
            "parent": target,
            "child": {
                "columns": {
                    "id": {"type": "integer", "primary_key": True},
                    "ref": source_column_spec,
                }
            },
        }
    }


@pytest.mark.parametrize(
    ("doc", "fragment"),
    [
        (
            fk_doc(
                {"id": {"type": "integer", "primary_key": True}},
                {"type": "integer", "foreign_key": {"table": "ghost", "column": "id"}},
            ),
            "unknown table 'ghost'",
        ),
        (
            fk_doc(
                {"id": {"type": "integer", "primary_key": True}},
                {"type": "integer", "foreign_key": {"table": "parent", "column": "nope"}},
            ),
            "unknown column 'parent.nope'",
        ),
        (
            fk_doc(
                {
                    "id": {"type": "integer", "primary_key": True},
                    "label": {"type": "varchar"},
                },
                {"type": "varchar", "foreign_key": {"table": "parent", "column": "label"}},
            ),
            "must reference a primary key or unique column",
        ),
        (
            fk_doc(
                {"a": {"type": "integer"}, "b": {"type": "integer"}},
                {"type": "integer", "foreign_key": {"table": "parent", "column": "a"}},
                target_pk=["a", "b"],
            ),
            "composite primary key",
        ),
        (
            fk_doc(
                {"id": {"type": "integer", "primary_key": True}},
                {
                    "type": "varchar",
                    "length": 8,
                    "foreign_key": {"table": "parent", "column": "id"},
                },
            ),
            "does not match",
        ),
    ],
)
def test_foreign_key_errors(doc, fragment):
    with pytest.raises(SchemaError) as excinfo:
        parse_schema(doc)
    assert fragment in str(excinfo.value)


# --------------------------------------------------------------------------- yaml level behaviour


def test_duplicate_yaml_keys_are_rejected():
    text = """
    tables:
      users:
        columns:
          id: {type: integer, primary_key: true}
          id: {type: integer, primary_key: true}
    """
    with pytest.raises(SchemaError, match="duplicate key 'id'"):
        parse_yaml(text)


def test_invalid_yaml_syntax_is_reported():
    with pytest.raises(SchemaError, match="invalid YAML"):
        parse_yaml("tables: [unclosed")


def test_multiple_errors_are_aggregated():
    doc = {
        "version": 3,
        "tables": {
            "t": {
                "columns": {
                    "id": {"type": "weird", "primary_key": True},
                    "x": {"type": "integer", "min": 5, "max": 1},
                }
            }
        },
    }
    with pytest.raises(SchemaError) as excinfo:
        parse_schema(doc)
    message = str(excinfo.value)
    assert "invalid schema:" in message
    assert "'version' must be 1" in message
    assert "unsupported type 'weird'" in message
    assert "must not be greater than 'max'" in message


def test_load_schema_from_file(tmp_path):
    path = tmp_path / "schema.yaml"
    path.write_text(
        """
        seed: 11
        tables:
          notes:
            rows: 3
            columns:
              id: {type: integer, primary_key: true, auto_increment: true}
              body: {type: text, not_null: true}
        """,
        encoding="utf-8",
    )
    schema = load_schema(path)
    assert schema.seed == 11
    assert schema.table("notes").rows == 3


def test_load_schema_missing_file(tmp_path):
    with pytest.raises(SchemaError, match="schema file not found"):
        load_schema(tmp_path / "missing.yaml")


def test_load_schema_directory_is_reported_as_unreadable(tmp_path):
    with pytest.raises(SchemaError, match="cannot read schema file"):
        load_schema(tmp_path)


def test_schema_lookup_helpers():
    schema = parse_schema(minimal_doc())
    with pytest.raises(SchemaError, match="unknown table 'ghost'"):
        schema.table("ghost")
    assert schema.table("users").column_names == ("id", "email")
    with pytest.raises(KeyError):
        schema.table("users").column("missing")


def test_parse_schema_does_not_mutate_input():
    doc = minimal_doc()
    snapshot = deepcopy(doc)
    parse_schema(doc)
    assert doc == snapshot
