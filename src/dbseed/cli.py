"""Command line interface for dbseed.

Commands::

    dbseed init [DIRECTORY]            write a starter schema (library.yaml)
    dbseed validate SCHEMA             check that a schema is valid
    dbseed plan SCHEMA [--rows T=N]    show generation order and row counts
    dbseed generate SCHEMA ...         generate data as SQL or CSV

Exit codes: 0 on success, 1 for schema / generation / argument-value errors,
2 for command line usage errors (argparse).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

from dbseed import __version__
from dbseed.errors import DbseedError
from dbseed.exporters import DIALECTS, render_inserts, write_csv_files
from dbseed.generator import generate_dataset, resolve_row_counts
from dbseed.graph import dependencies, table_order
from dbseed.schema import load_schema

PROG = "dbseed"
TEMPLATE_PATH = ("templates", "library.yaml")


def parse_row_overrides(items: Sequence[str]) -> dict[str, int]:
    """Turn ``["users=10", "orders=3"]`` into ``{"users": 10, "orders": 3}``."""
    overrides: dict[str, int] = {}
    for item in items:
        name, separator, raw_count = item.partition("=")
        if not separator or not name or not raw_count:
            raise ValueError(f"invalid --rows value '{item}', expected TABLE=COUNT")
        try:
            count = int(raw_count)
        except ValueError:
            raise ValueError(
                f"invalid row count in --rows '{item}': '{raw_count}' is not an integer"
            ) from None
        if count < 1:
            raise ValueError(f"row count must be at least 1 in --rows '{item}'")
        if name in overrides:
            raise ValueError(f"table '{name}' is given more than once in --rows")
        overrides[name] = count
    return overrides


def _cmd_validate(args: argparse.Namespace) -> int:
    schema = load_schema(args.schema)
    order = table_order(schema)
    print(f"schema is valid: {len(schema.tables)} table(s), generation order: {', '.join(order)}")
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    schema = load_schema(args.schema)
    order = table_order(schema)
    counts = resolve_row_counts(schema, parse_row_overrides(args.rows))
    parents = dependencies(schema)
    print("generation plan:")
    for index, name in enumerate(order, start=1):
        needed_by = sorted(parents[name])
        suffix = f"  <- {', '.join(needed_by)}" if needed_by else ""
        print(f"  {index}. {name} ({counts[name]} rows){suffix}")
    print(f"total: {sum(counts.values())} rows")
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    schema = load_schema(args.schema)
    overrides = parse_row_overrides(args.rows)
    dataset = generate_dataset(schema, seed=args.seed, rows=overrides, null_ratio=args.null_ratio)

    if args.format == "sql":
        sql = render_inserts(dataset, dialect=args.dialect, transaction=args.transaction)
        if args.output is None:
            sys.stdout.write(sql)
        else:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(sql, encoding="utf-8", newline="")
            print(
                f"wrote {dataset.total_rows} INSERT statement(s) for "
                f"{len(dataset.tables)} table(s) to {output}",
                file=sys.stderr,
            )
        return 0

    if args.output is None:
        raise ValueError("--format csv requires -o/--output DIRECTORY")
    paths = write_csv_files(dataset, args.output)
    for path in paths:
        print(f"wrote {path}", file=sys.stderr)
    print(
        f"wrote {dataset.total_rows} rows for {len(paths)} table(s) to {args.output}",
        file=sys.stderr,
    )
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.directory) / "schema.yaml"
    if target.exists() and not args.force:
        raise ValueError(f"{target} already exists (use --force to overwrite it)")
    template = resources.files("dbseed").joinpath(*TEMPLATE_PATH).read_text(encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(template, encoding="utf-8", newline="")
    print(f"wrote starter schema to {target}")
    print(f"next: {PROG} validate {target} && {PROG} generate {target} -o seed.sql")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Deterministic, constraint-aware test data generator for relational databases.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    validate = subparsers.add_parser("validate", help="check a schema file")
    validate.add_argument("schema", type=Path, help="path to the YAML schema")
    validate.set_defaults(handler=_cmd_validate)

    plan = subparsers.add_parser("plan", help="show generation order and row counts")
    plan.add_argument("schema", type=Path, help="path to the YAML schema")
    plan.add_argument(
        "--rows",
        action="append",
        default=[],
        metavar="TABLE=N",
        help="override the row count of a table (repeatable)",
    )
    plan.set_defaults(handler=_cmd_plan)

    generate = subparsers.add_parser("generate", help="generate data as SQL or CSV")
    generate.add_argument("schema", type=Path, help="path to the YAML schema")
    generate.add_argument(
        "-f",
        "--format",
        choices=("sql", "csv"),
        default="sql",
        help="output format (default: sql)",
    )
    generate.add_argument(
        "--dialect",
        choices=DIALECTS,
        default="sqlite",
        help="SQL dialect used for quoting and booleans (default: sqlite)",
    )
    generate.add_argument(
        "--seed",
        type=int,
        default=None,
        help="random seed (default: the schema 'seed', then 0)",
    )
    generate.add_argument(
        "--rows",
        action="append",
        default=[],
        metavar="TABLE=N",
        help="override the row count of a table (repeatable)",
    )
    generate.add_argument(
        "--null-ratio",
        type=float,
        default=0.0,
        metavar="RATIO",
        help="probability (0..1) that a nullable column is NULL (default: 0)",
    )
    generate.add_argument(
        "--transaction",
        action="store_true",
        help="wrap SQL output in BEGIN; ... COMMIT;",
    )
    generate.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        metavar="PATH",
        help="SQL output file, or target directory for CSV (required for CSV)",
    )
    generate.set_defaults(handler=_cmd_generate)

    init = subparsers.add_parser("init", help="write a starter schema file")
    init.add_argument(
        "directory",
        nargs="?",
        default=".",
        type=Path,
        help="directory that will contain schema.yaml (default: current directory)",
    )
    init.add_argument("--force", action="store_true", help="overwrite an existing schema.yaml")
    init.set_defaults(handler=_cmd_init)

    parser.set_defaults(handler=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point used by the ``dbseed`` console script and ``python -m dbseed``."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.handler is None:
        parser.print_help()
        return 2
    try:
        return args.handler(args)
    except (DbseedError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
