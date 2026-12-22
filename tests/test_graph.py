"""Tests for the table dependency graph."""

from __future__ import annotations

import pytest

from dbseed.errors import SchemaError
from dbseed.graph import dependencies, direct_dependencies, find_cycle, table_order
from dbseed.schema import parse_schema


def make_schema(tables: dict) -> object:
    return parse_schema({"tables": tables})


def id_table(rows: int | None = None, extra: dict | None = None) -> dict:
    table: dict = {"columns": {"id": {"type": "integer", "primary_key": True}}}
    if rows is not None:
        table["rows"] = rows
    if extra:
        table["columns"].update(extra)
    return table


def fk_ref(table: str, column: str = "id", nullable: bool = True) -> dict:
    spec: dict = {"type": "integer", "foreign_key": {"table": table, "column": column}}
    if nullable:
        spec["nullable"] = True
    else:
        spec["not_null"] = True
    return spec


def test_chain_is_ordered_parents_first():
    schema = make_schema(
        {
            "order_items": id_table(extra={"order_id": fk_ref("orders")}),
            "orders": id_table(extra={"customer_id": fk_ref("customers")}),
            "customers": id_table(),
        }
    )
    assert table_order(schema) == ["customers", "orders", "order_items"]


def test_independent_tables_are_sorted_alphabetically():
    schema = make_schema({"zebra": id_table(), "alpha": id_table(), "middle": id_table()})
    assert table_order(schema) == ["alpha", "middle", "zebra"]


def test_order_is_independent_of_yaml_order():
    tables_a = {
        "items": id_table(extra={"order_id": fk_ref("orders")}),
        "orders": id_table(extra={"user_id": fk_ref("users")}),
        "users": id_table(),
    }
    tables_b = {
        "users": id_table(),
        "orders": id_table(extra={"user_id": fk_ref("users")}),
        "items": id_table(extra={"order_id": fk_ref("orders")}),
    }
    assert table_order(make_schema(tables_a)) == table_order(make_schema(tables_b))


def test_diamond_dependency_waits_for_all_parents():
    schema = make_schema(
        {
            "leaf": id_table(
                extra={
                    "left_id": fk_ref("left_branch"),
                    "right_id": fk_ref("right_branch"),
                }
            ),
            "left_branch": id_table(extra={"root_id": fk_ref("root")}),
            "right_branch": id_table(extra={"root_id": fk_ref("root")}),
            "root": id_table(),
        }
    )
    order = table_order(schema)
    assert order.index("root") < order.index("left_branch") < order.index("leaf")
    assert order.index("root") < order.index("right_branch") < order.index("leaf")
    assert order == ["root", "left_branch", "right_branch", "leaf"]


def test_self_reference_is_not_a_dependency():
    schema = make_schema(
        {"categories": id_table(extra={"parent_id": fk_ref("categories")}), "books": id_table()}
    )
    assert direct_dependencies(schema.table("categories")) == set()
    assert table_order(schema) == ["books", "categories"]


def test_dependencies_map_lists_parents_without_self():
    schema = make_schema(
        {
            "categories": id_table(extra={"parent_id": fk_ref("categories")}),
            "books": id_table(extra={"category_id": fk_ref("categories")}),
        }
    )
    assert dependencies(schema) == {"categories": set(), "books": {"categories"}}


def test_multiple_foreign_keys_to_same_table_count_once():
    schema = make_schema(
        {
            "messages": id_table(
                extra={"sender_id": fk_ref("users"), "receiver_id": fk_ref("users")}
            ),
            "users": id_table(),
        }
    )
    assert dependencies(schema)["messages"] == {"users"}
    assert table_order(schema) == ["users", "messages"]


def test_simple_cycle_is_reported_with_path():
    schema = make_schema(
        {
            "a": id_table(extra={"b_id": fk_ref("b")}),
            "b": id_table(extra={"a_id": fk_ref("a")}),
        }
    )
    assert find_cycle(schema) == ["a", "b", "a"]
    with pytest.raises(SchemaError, match="circular foreign key dependency: a -> b -> a"):
        table_order(schema)


def test_longer_cycle_path_starts_from_smallest_table():
    schema = make_schema(
        {
            "c": id_table(extra={"a_id": fk_ref("a")}),
            "a": id_table(extra={"b_id": fk_ref("b")}),
            "b": id_table(extra={"c_id": fk_ref("c")}),
            "standalone": id_table(),
        }
    )
    assert find_cycle(schema) == ["a", "b", "c", "a"]
    with pytest.raises(SchemaError) as excinfo:
        table_order(schema)
    assert "circular foreign key dependency: a -> b -> c -> a" in str(excinfo.value)


def test_acyclic_schema_has_empty_cycle():
    schema = make_schema(
        {"users": id_table(), "posts": id_table(extra={"user_id": fk_ref("users")})}
    )
    assert find_cycle(schema) == []


def test_cycle_detected_even_when_other_tables_come_first():
    schema = make_schema(
        {
            "alpha": id_table(),
            "beta": id_table(extra={"gamma_id": fk_ref("gamma")}),
            "gamma": id_table(extra={"beta_id": fk_ref("beta")}),
        }
    )
    with pytest.raises(SchemaError, match="beta -> gamma -> beta"):
        table_order(schema)
