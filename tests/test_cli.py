"""Tests for the command line interface."""

from __future__ import annotations

import subprocess
import sys

import pytest

from dbseed import __version__
from dbseed.cli import main, parse_row_overrides

ROW_ARGS = [
    "--rows",
    "categories=2",
    "--rows",
    "books=3",
    "--rows",
    "members=2",
    "--rows",
    "loans=4",
]


@pytest.fixture
def schema_path(tmp_path):
    assert main(["init", str(tmp_path)]) == 0
    return tmp_path / "schema.yaml"


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --------------------------------------------------------------------------- row override parsing


def test_parse_row_overrides_valid():
    assert parse_row_overrides(["users=10", "orders=3"]) == {"users": 10, "orders": 3}
    assert parse_row_overrides([]) == {}


@pytest.mark.parametrize(
    ("items", "fragment"),
    [
        (["users"], "expected TABLE=COUNT"),
        (["=5"], "expected TABLE=COUNT"),
        (["users="], "expected TABLE=COUNT"),
        (["users=abc"], "is not an integer"),
        (["users=0"], "must be at least 1"),
        (["users=-2"], "must be at least 1"),
        (["users=1", "users=2"], "more than once"),
    ],
)
def test_parse_row_overrides_invalid(items, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_row_overrides(items)


# --------------------------------------------------------------------------- global options


def test_no_command_prints_help_and_returns_2(capsys):
    code, out, err = run(capsys)
    assert code == 2
    assert "usage: dbseed" in out
    assert err == ""


def test_version_option(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_help_option(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "validate" in out and "generate" in out and "plan" in out and "init" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["validate"],
        ["generate", "schema.yaml", "--format", "json"],
        ["generate", "schema.yaml", "--dialect", "oracle"],
        ["generate", "schema.yaml", "--null-ratio", "abc"],
        ["frobnicate"],
    ],
)
def test_usage_errors_exit_with_code_2(argv, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(argv)
    assert excinfo.value.code == 2
    assert "usage: dbseed" in capsys.readouterr().err


# --------------------------------------------------------------------------- init


def test_init_writes_starter_schema(tmp_path, capsys):
    code, out, err = run(capsys, "init", str(tmp_path))
    assert code == 0
    assert err == ""
    assert "wrote starter schema" in out
    target = tmp_path / "schema.yaml"
    assert target.exists()
    assert "tables:" in target.read_text(encoding="utf-8")


def test_init_creates_missing_directories(tmp_path, capsys):
    target_dir = tmp_path / "nested" / "project"
    code, out, _ = run(capsys, "init", str(target_dir))
    assert code == 0
    assert (target_dir / "schema.yaml").exists()
    assert str(target_dir / "schema.yaml") in out


def test_init_refuses_to_overwrite_without_force(tmp_path, capsys):
    run(capsys, "init", str(tmp_path))
    target = tmp_path / "schema.yaml"
    target.write_text("custom: true\n", encoding="utf-8")

    code, _, err = run(capsys, "init", str(tmp_path))
    assert code == 1
    assert "already exists" in err
    assert target.read_text(encoding="utf-8") == "custom: true\n"

    code, _, _ = run(capsys, "init", str(tmp_path), "--force")
    assert code == 0
    assert "tables:" in target.read_text(encoding="utf-8")


def test_init_output_can_be_validated(tmp_path, capsys):
    run(capsys, "init", str(tmp_path))
    code, out, _ = run(capsys, "validate", str(tmp_path / "schema.yaml"))
    assert code == 0
    assert "schema is valid: 4 table(s)" in out


# --------------------------------------------------------------------------- validate


def test_validate_ok(schema_path, capsys):
    code, out, err = run(capsys, "validate", str(schema_path))
    assert code == 0
    assert err == ""
    assert out == (
        "schema is valid: 4 table(s), generation order: categories, books, members, loans\n"
    )


def test_validate_invalid_schema(tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("tables: {}\n", encoding="utf-8")
    code, out, err = run(capsys, "validate", str(bad))
    assert code == 1
    assert out == ""
    assert err.startswith("error: invalid schema:")
    assert "'tables' must be a non-empty mapping" in err


def test_validate_missing_file(tmp_path, capsys):
    code, out, err = run(capsys, "validate", str(tmp_path / "missing.yaml"))
    assert code == 1
    assert out == ""
    assert "schema file not found" in err


def test_validate_reports_cycles(tmp_path, capsys):
    cyclic = tmp_path / "cycle.yaml"
    cyclic.write_text(
        """
        tables:
          a:
            columns:
              id: {type: integer, primary_key: true}
              b_id: {type: integer, nullable: true, foreign_key: {table: b, column: id}}
          b:
            columns:
              id: {type: integer, primary_key: true}
              a_id: {type: integer, nullable: true, foreign_key: {table: a, column: id}}
        """,
        encoding="utf-8",
    )
    code, _, err = run(capsys, "validate", str(cyclic))
    assert code == 1
    assert "circular foreign key dependency: a -> b -> a" in err


# --------------------------------------------------------------------------- plan


def test_plan_default(schema_path, capsys):
    code, out, err = run(capsys, "plan", str(schema_path))
    assert code == 0
    assert err == ""
    assert out == (
        "generation plan:\n"
        "  1. categories (5 rows)\n"
        "  2. books (30 rows)  <- categories\n"
        "  3. members (20 rows)\n"
        "  4. loans (60 rows)  <- books, members\n"
        "total: 115 rows\n"
    )


def test_plan_with_row_overrides(schema_path, capsys):
    code, out, _ = run(
        capsys, "plan", str(schema_path), "--rows", "categories=2", "--rows", "loans=3"
    )
    assert code == 0
    assert "  1. categories (2 rows)" in out
    assert "  4. loans (3 rows)  <- books, members" in out
    assert "total: 55 rows" in out


def test_plan_rejects_unknown_table_in_rows(schema_path, capsys):
    code, out, err = run(capsys, "plan", str(schema_path), "--rows", "ghost=3")
    assert code == 1
    assert out == ""
    assert "unknown table(s) in row overrides: ghost" in err


def test_plan_rejects_malformed_rows(schema_path, capsys):
    code, _, err = run(capsys, "plan", str(schema_path), "--rows", "loans")
    assert code == 1
    assert "expected TABLE=COUNT" in err


# --------------------------------------------------------------------------- generate: SQL


def test_generate_sql_to_stdout(schema_path, capsys):
    code, out, err = run(capsys, "generate", str(schema_path), *ROW_ARGS)
    assert code == 0
    assert err == ""
    lines = out.splitlines()
    assert lines[0] == "-- Generated by dbseed (seed=2024, dialect=sqlite)"
    inserts = lines[1:]
    assert len(inserts) == 11
    assert all(line.startswith("INSERT INTO ") and line.endswith(");") for line in inserts)
    assert inserts[0].startswith('INSERT INTO "categories" ("id", "name", "parent_id") VALUES (1, ')
    assert out.index('INSERT INTO "categories"') < out.index('INSERT INTO "books"')
    assert out.index('INSERT INTO "books"') < out.index('INSERT INTO "loans"')
    assert out.index('INSERT INTO "members"') < out.index('INSERT INTO "loans"')


def test_generate_sql_is_deterministic_for_same_seed(schema_path, capsys):
    first = run(capsys, "generate", str(schema_path), "--seed", "7", *ROW_ARGS)[1]
    second = run(capsys, "generate", str(schema_path), "--seed", "7", *ROW_ARGS)[1]
    other = run(capsys, "generate", str(schema_path), "--seed", "8", *ROW_ARGS)[1]
    assert first == second
    assert first != other
    assert "(seed=7," in first
    assert "(seed=8," in other


def test_generate_uses_schema_seed_by_default(schema_path, capsys):
    default = run(capsys, "generate", str(schema_path), *ROW_ARGS)[1]
    explicit = run(capsys, "generate", str(schema_path), "--seed", "2024", *ROW_ARGS)[1]
    assert default == explicit


def test_generate_to_output_file(schema_path, tmp_path, capsys):
    stdout_sql = run(capsys, "generate", str(schema_path), *ROW_ARGS)[1]
    output = tmp_path / "nested" / "out" / "seed.sql"
    code, out, err = run(capsys, "generate", str(schema_path), *ROW_ARGS, "-o", str(output))
    assert code == 0
    assert out == ""
    assert f"wrote 11 INSERT statement(s) for 4 table(s) to {output}" in err
    assert output.read_text(encoding="utf-8") == stdout_sql


def test_generate_mysql_dialect(schema_path, capsys):
    code, out, _ = run(capsys, "generate", str(schema_path), "--dialect", "mysql", *ROW_ARGS)
    assert code == 0
    assert out.splitlines()[0] == "-- Generated by dbseed (seed=2024, dialect=mysql)"
    assert "INSERT INTO `categories` (`id`, `name`, `parent_id`) VALUES" in out


def test_generate_postgres_dialect(schema_path, capsys):
    code, out, _ = run(
        capsys,
        "generate",
        str(schema_path),
        "--dialect",
        "postgres",
        "--rows",
        "categories=1",
        "--rows",
        "books=1",
        "--rows",
        "members=12",
        "--rows",
        "loans=1",
    )
    assert code == 0
    assert out.splitlines()[0] == "-- Generated by dbseed (seed=2024, dialect=postgres)"
    assert 'INSERT INTO "members" (' in out
    assert ("TRUE" in out) and ("FALSE" in out)


def test_generate_transaction_wraps_output(schema_path, capsys):
    code, out, _ = run(capsys, "generate", str(schema_path), "--transaction", *ROW_ARGS)
    assert code == 0
    lines = out.splitlines()
    assert lines[1] == "BEGIN;"
    assert lines[-1] == "COMMIT;"
    assert lines[2].startswith('INSERT INTO "categories" ("id", "name", "parent_id") VALUES (1, ')


def test_generate_null_ratio_adds_nulls(schema_path, capsys):
    code, out, _ = run(capsys, "generate", str(schema_path), "--null-ratio", "1.0", *ROW_ARGS)
    assert code == 0
    assert "NULL" in out


def test_generate_rejects_out_of_range_null_ratio(schema_path, capsys):
    code, out, err = run(capsys, "generate", str(schema_path), "--null-ratio", "1.5", *ROW_ARGS)
    assert code == 1
    assert out == ""
    assert "null_ratio must be between 0 and 1" in err


def test_generate_rejects_unknown_table_override(schema_path, capsys):
    code, _, err = run(capsys, "generate", str(schema_path), "--rows", "ghost=1")
    assert code == 1
    assert "unknown table(s) in row overrides: ghost" in err


def test_generate_reports_unsatisfiable_unique_constraint(tmp_path, capsys):
    tiny = tmp_path / "tiny.yaml"
    tiny.write_text(
        """
        tables:
          tickets:
            rows: 5
            columns:
              id: {type: integer, primary_key: true, auto_increment: true}
              code: {type: enum, values: [A, B], unique: true, not_null: true}
        """,
        encoding="utf-8",
    )
    code, out, err = run(capsys, "generate", str(tiny))
    assert code == 1
    assert out == ""
    assert "could not satisfy the key / unique constraints on id, code" in err


# --------------------------------------------------------------------------- generate: CSV


def test_generate_csv_requires_output(schema_path, capsys):
    code, out, err = run(capsys, "generate", str(schema_path), "-f", "csv", *ROW_ARGS)
    assert code == 1
    assert out == ""
    assert "--format csv requires -o/--output DIRECTORY" in err


def test_generate_csv_writes_one_file_per_table(schema_path, tmp_path, capsys):
    out_dir = tmp_path / "csv-out"
    code, out, err = run(
        capsys, "generate", str(schema_path), "-f", "csv", "-o", str(out_dir), *ROW_ARGS
    )
    assert code == 0
    assert out == ""
    expected_rows = {"categories": 2, "books": 3, "members": 2, "loans": 4}
    for table, rows in expected_rows.items():
        path = out_dir / f"{table}.csv"
        assert path.exists()
        assert f"wrote {path}" in err
        assert len(path.read_text(encoding="utf-8").splitlines()) == rows + 1
    assert f"wrote 11 rows for 4 table(s) to {out_dir}" in err
    assert (out_dir / "categories.csv").read_text(encoding="utf-8").splitlines()[0] == (
        "id,name,parent_id"
    )


# --------------------------------------------------------------------------- module entry point


def test_module_entry_point(schema_path):
    result = subprocess.run(
        [sys.executable, "-m", "dbseed", "validate", str(schema_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0
    assert "schema is valid: 4 table(s)" in result.stdout

    missing = subprocess.run(
        [sys.executable, "-m", "dbseed", "validate", str(schema_path) + ".missing"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert missing.returncode == 1
    assert "schema file not found" in missing.stderr
