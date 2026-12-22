"""Tests for the seeded data generator."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from dbseed.errors import GenerationError, SchemaError
from dbseed.generator import generate_dataset
from dbseed.schema import parse_schema


def blog_schema(users_rows: int = 5, posts_rows: int = 20) -> object:
    return parse_schema(
        {
            "seed": 42,
            "tables": {
                "users": {
                    "rows": users_rows,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "username": {
                            "type": "varchar",
                            "length": 12,
                            "unique": True,
                            "not_null": True,
                        },
                        "age": {"type": "integer", "min": 18, "max": 25, "not_null": True},
                        "bio": {"type": "text", "nullable": True},
                    },
                },
                "posts": {
                    "rows": posts_rows,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "user_id": {
                            "type": "integer",
                            "not_null": True,
                            "foreign_key": {"table": "users", "column": "id"},
                        },
                        "title": {"type": "varchar", "length": 20, "not_null": True},
                    },
                },
            },
        }
    )


def single_table(column_spec: dict, rows: int = 30, **column_extras) -> object:
    columns = {
        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
        "value": column_spec,
    }
    columns.update(column_extras)
    return parse_schema({"tables": {"t": {"rows": rows, "columns": columns}}})


# --------------------------------------------------------------------------- row counts and seeds


def test_rows_come_from_schema_and_can_be_overridden():
    schema = blog_schema()
    dataset = generate_dataset(schema)
    assert dataset.table_names == ["users", "posts"]
    assert len(dataset.table("users")) == 5
    assert len(dataset.table("posts")) == 20
    assert dataset.total_rows == 25

    smaller = generate_dataset(schema, rows={"posts": 3, "users": 2})
    assert len(smaller.table("posts")) == 3
    assert len(smaller.table("users")) == 2


def test_generated_table_exposes_columns_and_values():
    data = generate_dataset(blog_schema()).table("users")
    assert data.columns == ("id", "username", "age", "bio")
    assert data.column_values("id") == [1, 2, 3, 4, 5]
    with pytest.raises(KeyError):
        data.column_values("missing")


def test_unknown_table_lookup_raises():
    dataset = generate_dataset(blog_schema())
    with pytest.raises(GenerationError, match="unknown table 'ghost'"):
        dataset.table("ghost")


def test_unknown_table_in_row_overrides_is_rejected():
    with pytest.raises(GenerationError, match="unknown table\\(s\\) in row overrides: ghost"):
        generate_dataset(blog_schema(), rows={"ghost": 1})


def test_missing_row_count_is_rejected():
    schema = parse_schema(
        {"tables": {"t": {"columns": {"id": {"type": "integer", "primary_key": True}}}}}
    )
    with pytest.raises(GenerationError, match="row count for table 't' is not set"):
        generate_dataset(schema)


@pytest.mark.parametrize("count", [0, -3, True, "5"])
def test_invalid_row_override_is_rejected(count):
    with pytest.raises(GenerationError, match="must be a positive integer"):
        generate_dataset(blog_schema(), rows={"posts": count})


def test_schema_seed_is_used_by_default():
    dataset = generate_dataset(blog_schema())
    assert dataset.seed == 42


def test_explicit_seed_overrides_schema_seed():
    assert generate_dataset(blog_schema(), seed=7).seed == 7


def test_seed_defaults_to_zero_when_schema_has_none():
    schema = parse_schema(
        {"tables": {"t": {"rows": 2, "columns": {"id": {"type": "integer", "primary_key": True}}}}}
    )
    assert generate_dataset(schema).seed == 0


@pytest.mark.parametrize("bad_seed", [True, "abc", 1.5])
def test_invalid_seed_is_rejected(bad_seed):
    with pytest.raises(GenerationError, match="seed must be an integer"):
        generate_dataset(blog_schema(), seed=bad_seed)


def test_same_seed_is_reproducible_and_different_seed_differs():
    schema = blog_schema()
    first = generate_dataset(schema, seed=123).table("users")
    second = generate_dataset(schema, seed=123).table("users")
    other = generate_dataset(schema, seed=124).table("users")
    assert first == second
    assert first != other


def test_tables_have_independent_random_streams():
    schema = parse_schema(
        {
            "tables": {
                "alpha": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "label": {"type": "varchar", "length": 10},
                    },
                },
                "beta": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "label": {"type": "varchar", "length": 10},
                    },
                },
            }
        }
    )
    base = generate_dataset(schema, seed=5, rows={"alpha": 4, "beta": 3})
    changed = generate_dataset(schema, seed=5, rows={"alpha": 4, "beta": 9})
    assert base.table("alpha") == changed.table("alpha")


# --------------------------------------------------------------------------- column types


def test_integer_column_stays_inside_bounds():
    data = generate_dataset(
        single_table({"type": "integer", "min": 18, "max": 25, "not_null": True})
    )
    values = data.table("t").column_values("value")
    assert all(isinstance(value, int) for value in values)
    assert all(18 <= value <= 25 for value in values)
    assert len(set(values)) > 1


def test_integer_default_bounds_are_used():
    data = generate_dataset(single_table({"type": "integer", "not_null": True}))
    values = data.table("t").column_values("value")
    assert all(1 <= value <= 1000 for value in values)


def test_bigint_column_uses_bigger_default_range():
    data = generate_dataset(single_table({"type": "bigint", "not_null": True}, rows=60))
    values = data.table("t").column_values("value")
    assert all(1 <= value <= 1_000_000 for value in values)
    assert max(values) > 1000


def test_decimal_column_has_fixed_precision_and_stays_in_range():
    column = {"type": "decimal", "min": 1.5, "max": 9.99, "precision": 2, "not_null": True}
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(isinstance(value, Decimal) for value in values)
    assert all(Decimal("1.5") <= value <= Decimal("9.99") for value in values)
    assert all(-value.as_tuple().exponent <= 2 for value in values)


def test_decimal_with_zero_precision_produces_integers():
    column = {"type": "decimal", "min": 0, "max": 5, "precision": 0, "not_null": True}
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(value == value.to_integral_value() for value in values)
    assert all(0 <= value <= 5 for value in values)


def test_float_column_stays_in_range():
    column = {"type": "float", "min": 1.25, "max": 2.5, "not_null": True}
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(isinstance(value, float) for value in values)
    assert all(1.25 <= value <= 2.5 for value in values)


def test_boolean_column_generates_both_values():
    values = generate_dataset(single_table({"type": "boolean", "not_null": True})).table("t")
    result = values.column_values("value")
    assert all(isinstance(value, bool) for value in result)
    assert set(result) == {True, False}


def test_varchar_column_respects_length_limit():
    column = {"type": "varchar", "length": 5, "not_null": True}
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(isinstance(value, str) for value in values)
    assert all(1 <= len(value) <= 5 for value in values)
    assert all(value.isalpha() and value.islower() for value in values)


def test_varchar_single_character_length():
    column = {"type": "varchar", "length": 1, "not_null": True}
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(len(value) == 1 for value in values)


def test_text_column_generates_several_words():
    values = generate_dataset(single_table({"type": "text", "not_null": True})).table("t")
    for sentence in values.column_values("value"):
        words = sentence.split(" ")
        assert 3 <= len(words) <= 6
        assert all(word.isalpha() for word in words)


def test_date_column_stays_inside_bounds():
    column = {"type": "date", "min": "2024-03-01", "max": "2024-03-10", "not_null": True}
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(isinstance(value, date) and not isinstance(value, datetime) for value in values)
    assert all(date(2024, 3, 1) <= value <= date(2024, 3, 10) for value in values)


def test_datetime_column_stays_inside_bounds():
    column = {
        "type": "datetime",
        "min": "2024-03-01 08:00:00",
        "max": "2024-03-01 09:00:00",
        "not_null": True,
    }
    values = generate_dataset(single_table(column)).table("t").column_values("value")
    assert all(isinstance(value, datetime) for value in values)
    assert all(
        datetime(2024, 3, 1, 8, 0) <= value <= datetime(2024, 3, 1, 9, 0) for value in values
    )


def test_enum_column_only_uses_declared_values():
    column = {"type": "enum", "values": ["new", "paid", "done"], "not_null": True}
    values = generate_dataset(single_table(column, rows=40)).table("t").column_values("value")
    assert set(values) == {"new", "paid", "done"}


# --------------------------------------------------------------------------- uniqueness


def test_auto_increment_primary_key_is_sequential():
    dataset = generate_dataset(blog_schema(users_rows=7, posts_rows=3))
    assert dataset.table("users").column_values("id") == [1, 2, 3, 4, 5, 6, 7]
    assert dataset.table("posts").column_values("id") == [1, 2, 3]


def test_unique_columns_do_not_repeat():
    username = {
        "type": "varchar",
        "length": 12,
        "unique": True,
        "not_null": True,
    }
    values = generate_dataset(single_table(username, rows=40)).table("t").column_values("value")
    assert len(set(values)) == len(values)


def test_random_primary_key_is_unique_within_domain():
    columns = {
        "id": {"type": "integer", "primary_key": True, "min": 1, "max": 5},
        "label": {"type": "varchar", "length": 6},
    }
    schema = parse_schema({"tables": {"t": {"rows": 5, "columns": columns}}})
    ids = generate_dataset(schema).table("t").column_values("id")
    assert sorted(ids) == [1, 2, 3, 4, 5]


def test_unique_domain_too_small_raises_generation_error():
    column = {"type": "enum", "values": ["a", "b"], "unique": True, "not_null": True}
    schema = single_table(column, rows=5)
    with pytest.raises(GenerationError) as excinfo:
        generate_dataset(schema)
    message = str(excinfo.value)
    assert "table 't'" in message
    assert "after 100 attempts" in message
    assert "too small for 5 rows" in message


def test_nullable_unique_column_allows_repeated_nulls():
    column = {"type": "integer", "min": 1, "max": 2, "unique": True}
    schema = single_table(column, rows=6)
    values = generate_dataset(schema, null_ratio=0.6).table("t").column_values("value")
    assert values.count(None) >= 2
    non_null = [value for value in values if value is not None]
    assert len(set(non_null)) == len(non_null)


# --------------------------------------------------------------------------- composite keys


def composite_schema(rows: int) -> object:
    return parse_schema(
        {
            "tables": {
                "pairs": {
                    "rows": rows,
                    "primary_key": ["a", "b"],
                    "columns": {
                        "a": {"type": "integer", "min": 1, "max": 3},
                        "b": {"type": "integer", "min": 1, "max": 3},
                        "note": {"type": "varchar", "length": 8},
                    },
                }
            }
        }
    )


def test_composite_primary_key_is_unique_as_tuple():
    rows = generate_dataset(composite_schema(rows=6)).table("pairs").rows
    pairs = [(row[0], row[1]) for row in rows]
    assert len(set(pairs)) == 6
    # Individual columns of a composite key may repeat.
    assert len({row[0] for row in rows}) < 6


def test_composite_primary_key_exhaustion_raises():
    with pytest.raises(GenerationError, match="constraints on a, b"):
        generate_dataset(composite_schema(rows=10))


# --------------------------------------------------------------------------- foreign keys


def test_foreign_keys_reference_existing_parent_rows():
    dataset = generate_dataset(blog_schema(users_rows=5, posts_rows=40))
    user_ids = set(dataset.table("users").column_values("id"))
    post_users = dataset.table("posts").column_values("user_id")
    assert set(post_users) <= user_ids
    assert len(set(post_users)) > 1


def test_foreign_key_can_reference_unique_column():
    schema = parse_schema(
        {
            "tables": {
                "users": {
                    "rows": 4,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "code": {"type": "varchar", "length": 8, "unique": True, "not_null": True},
                    },
                },
                "orders": {
                    "rows": 30,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "user_code": {
                            "type": "varchar",
                            "length": 8,
                            "not_null": True,
                            "foreign_key": {"table": "users", "column": "code"},
                        },
                    },
                },
            }
        }
    )
    dataset = generate_dataset(schema)
    assert set(dataset.table("orders").column_values("user_code")) <= set(
        dataset.table("users").column_values("code")
    )


def test_self_referencing_foreign_key_points_to_earlier_rows():
    schema = parse_schema(
        {
            "tables": {
                "categories": {
                    "rows": 8,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "name": {"type": "varchar", "length": 10, "not_null": True},
                        "parent_id": {
                            "type": "integer",
                            "nullable": True,
                            "foreign_key": {"table": "categories", "column": "id"},
                        },
                    },
                }
            }
        }
    )
    rows = generate_dataset(schema).table("categories").rows
    ids = [row[0] for row in rows]
    parents = [row[2] for row in rows]
    assert parents[0] is None  # the root has no earlier row to point at
    for index in range(1, len(rows)):
        parent = parents[index]
        assert parent is not None
        assert parent in ids[:index]
        assert parent < ids[index]


def test_non_nullable_self_reference_cannot_start():
    schema = parse_schema(
        {
            "tables": {
                "nodes": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "parent_id": {
                            "type": "integer",
                            "not_null": True,
                            "foreign_key": {"table": "nodes", "column": "id"},
                        },
                    },
                }
            }
        }
    )
    with pytest.raises(GenerationError, match="no parent value available for foreign key"):
        generate_dataset(schema)


# --------------------------------------------------------------------------- null handling


def test_null_ratio_makes_nullable_columns_null():
    schema = blog_schema(users_rows=60, posts_rows=2)
    values = generate_dataset(schema, null_ratio=0.5).table("users").column_values("bio")
    assert None in values
    assert any(value is not None for value in values)


def test_null_ratio_zero_produces_no_nulls():
    schema = blog_schema(users_rows=60, posts_rows=2)
    values = generate_dataset(schema, null_ratio=0.0).table("users").column_values("bio")
    assert all(value is not None for value in values)


def test_null_ratio_one_nulls_every_nullable_column_but_keeps_required_columns():
    schema = blog_schema(users_rows=10, posts_rows=2)
    users = generate_dataset(schema, null_ratio=1.0).table("users")
    assert users.column_values("bio") == [None] * 10
    assert all(value is not None for value in users.column_values("username"))
    assert all(value is not None for value in users.column_values("age"))


def test_nullable_foreign_key_sometimes_null():
    schema = parse_schema(
        {
            "tables": {
                "users": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True}
                    },
                },
                "tasks": {
                    "rows": 60,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "assignee_id": {
                            "type": "integer",
                            "nullable": True,
                            "foreign_key": {"table": "users", "column": "id"},
                        },
                    },
                },
            }
        }
    )
    dataset = generate_dataset(schema, null_ratio=0.5)
    assignees = dataset.table("tasks").column_values("assignee_id")
    assert None in assignees
    assert set(assignees) - {None} <= {1, 2, 3}


@pytest.mark.parametrize("ratio", [-0.1, 1.1, "0.5", True])
def test_invalid_null_ratio_is_rejected(ratio):
    with pytest.raises(GenerationError, match="null_ratio must be between 0 and 1"):
        generate_dataset(blog_schema(), null_ratio=ratio)


def test_foreign_key_with_all_null_parent_values_fails():
    schema = parse_schema(
        {
            "tables": {
                "parents": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "code": {"type": "integer", "unique": True, "nullable": True},
                    },
                },
                "children": {
                    "rows": 3,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True, "auto_increment": True},
                        "parent_code": {
                            "type": "integer",
                            "not_null": True,
                            "foreign_key": {"table": "parents", "column": "code"},
                        },
                    },
                },
            }
        }
    )
    with pytest.raises(GenerationError, match="no parent value available"):
        generate_dataset(schema, null_ratio=1.0)


def test_cyclic_foreign_keys_are_rejected_before_generation():
    schema = parse_schema(
        {
            "tables": {
                "a": {
                    "rows": 2,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "b_id": {
                            "type": "integer",
                            "nullable": True,
                            "foreign_key": {"table": "b", "column": "id"},
                        },
                    },
                },
                "b": {
                    "rows": 2,
                    "columns": {
                        "id": {"type": "integer", "primary_key": True},
                        "a_id": {
                            "type": "integer",
                            "nullable": True,
                            "foreign_key": {"table": "a", "column": "id"},
                        },
                    },
                },
            }
        }
    )
    with pytest.raises(SchemaError, match="circular foreign key dependency"):
        generate_dataset(schema)
