"""Schema model and YAML loader for dbseed.

A schema is a YAML document that describes tables, their columns (types and
constraints) and how many rows to generate for each table.  Loading and
validation are combined in :func:`load_schema` / :func:`parse_schema`: a
:class:`Schema` instance that exists is always valid.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from dbseed.errors import SchemaError

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def is_valid_identifier(name: object) -> bool:
    """Return True when ``name`` is a plain SQL identifier.

    Table and column names are limited to ``[A-Za-z_][A-Za-z0-9_]*``.  This
    keeps generated SQL and CSV file names predictable and rules out path
    tricks such as ``../users``.
    """
    return isinstance(name, str) and bool(_IDENTIFIER_RE.match(name))


TYPE_ALIASES = {
    "int": "integer",
    "bool": "boolean",
    "str": "varchar",
    "char": "varchar",
    "timestamp": "datetime",
}
SUPPORTED_TYPES = frozenset(
    {
        "integer",
        "bigint",
        "decimal",
        "float",
        "boolean",
        "varchar",
        "text",
        "date",
        "datetime",
        "enum",
    }
)
COLUMN_KEYS = frozenset(
    {
        "type",
        "primary_key",
        "auto_increment",
        "unique",
        "not_null",
        "nullable",
        "length",
        "precision",
        "min",
        "max",
        "values",
        "foreign_key",
    }
)
TABLE_KEYS = frozenset({"rows", "columns", "primary_key"})
TOP_KEYS = frozenset({"version", "seed", "tables"})
FOREIGN_KEY_KEYS = frozenset({"table", "column"})

DEFAULT_INT_MIN = 1
DEFAULT_INT_MAX = 1000
DEFAULT_BIGINT_MAX = 1_000_000
DEFAULT_DECIMAL_MIN = 0.0
DEFAULT_DECIMAL_MAX = 1000.0
DEFAULT_DATE_MIN = date(2000, 1, 1)
DEFAULT_DATE_MAX = date(2030, 12, 31)
DEFAULT_DATETIME_MIN = datetime(2000, 1, 1, 0, 0, 0)
DEFAULT_DATETIME_MAX = datetime(2030, 12, 31, 23, 59, 59)

_DATE_TYPES = ("date", "datetime")
_NUMERIC_TYPES = ("integer", "bigint", "decimal", "float")


@dataclass(frozen=True)
class ForeignKey:
    """A single-column foreign key pointing at ``table.column``."""

    table: str
    column: str


@dataclass(frozen=True)
class Column:
    """One column of a table with its type and constraints."""

    name: str
    type: str
    primary_key: bool = False
    auto_increment: bool = False
    unique: bool = False
    not_null: bool = False
    length: int | None = None
    precision: int = 2
    min: Any = None
    max: Any = None
    values: tuple[Any, ...] = ()
    foreign_key: ForeignKey | None = None

    @property
    def nullable(self) -> bool:
        """Primary key columns and ``not_null`` columns can never be NULL."""
        return not (self.primary_key or self.not_null)


@dataclass(frozen=True)
class Table:
    """A table definition: ordered columns, primary key and row count."""

    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    rows: int | None = None

    def column(self, name: str) -> Column:
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(name)

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    @property
    def unique_columns(self) -> tuple[Column, ...]:
        """Columns that declare their own ``unique`` constraint.

        The primary key is checked separately, because a composite key is
        unique as a tuple but its individual columns are not.
        """
        return tuple(column for column in self.columns if column.unique)

    def column_index(self, name: str) -> int:
        return self.column_names.index(name)


@dataclass(frozen=True)
class Schema:
    """A validated collection of tables."""

    tables: Mapping[str, Table]
    version: int = 1
    seed: int | None = None

    def table(self, name: str) -> Table:
        try:
            return self.tables[name]
        except KeyError:
            raise SchemaError(f"unknown table '{name}'") from None

    @property
    def table_names(self) -> list[str]:
        return list(self.tables)


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicated mapping keys instead of overwriting them."""


def _construct_mapping(
    loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict:
    mapping: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicated = key in mapping
        except TypeError:  # unhashable key, let yaml report it later
            duplicated = False
        if duplicated:
            raise SchemaError(f"duplicate key '{key}' at line {key_node.start_mark.line + 1}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _format_unknown(keys: set[str], allowed: frozenset[str]) -> str:
    return ", ".join(sorted(keys - allowed))


class _Parser:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def fail(self, message: str) -> None:
        self.errors.append(message)

    # -- primitive helpers -------------------------------------------------
    def parse_int(self, value: Any, ctx: str) -> int | None:
        if _is_int(value):
            return value
        self.fail(f"{ctx}: expected an integer, got {value!r}")
        return None

    def parse_number(self, value: Any, ctx: str) -> int | float | None:
        if _is_number(value):
            return value
        self.fail(f"{ctx}: expected a number, got {value!r}")
        return None

    def parse_date(self, value: Any, ctx: str) -> date | None:
        if isinstance(value, datetime):
            self.fail(f"{ctx}: expected a date (YYYY-MM-DD), got a datetime {value!r}")
            return None
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError:
                pass
        self.fail(f"{ctx}: expected a date in YYYY-MM-DD format, got {value!r}")
        return None

    def parse_datetime(self, value: Any, ctx: str) -> datetime | None:
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                self.fail(f"{ctx}: timezone-aware datetimes are not supported, got {value!r}")
                return None
            return value
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                pass
            else:
                if parsed.tzinfo is not None:
                    self.fail(f"{ctx}: timezone-aware datetimes are not supported, got {value!r}")
                    return None
                return parsed
        self.fail(f"{ctx}: expected a datetime in ISO format, got {value!r}")
        return None

    # -- columns -----------------------------------------------------------
    def parse_column(self, table: str, name: Any, spec: Any, pk_names: list[str]) -> Column | None:
        ctx = f"table '{table}', column '{name}'"
        if not is_valid_identifier(name):
            self.fail(
                f"table '{table}': column names must be identifiers "
                f"(letters, digits, underscore), got {name!r}"
            )
            return None
        if spec is None:
            spec = {}
        if not isinstance(spec, Mapping):
            self.fail(f"{ctx}: definition must be a mapping")
            return None
        unknown = set(spec) - COLUMN_KEYS
        if unknown:
            self.fail(f"{ctx}: unknown option(s): {_format_unknown(unknown, COLUMN_KEYS)}")
        raw_type = spec.get("type")
        if raw_type is None:
            self.fail(f"{ctx}: missing required option 'type'")
            return None
        if not isinstance(raw_type, str):
            self.fail(f"{ctx}: 'type' must be a string, got {raw_type!r}")
            return None
        ctype = TYPE_ALIASES.get(raw_type.lower(), raw_type.lower())
        if ctype not in SUPPORTED_TYPES:
            self.fail(
                f"{ctx}: unsupported type '{raw_type}' "
                f"(supported: {', '.join(sorted(SUPPORTED_TYPES))})"
            )
            return None

        flags: dict[str, bool] = {}
        for flag in ("primary_key", "auto_increment", "unique", "not_null"):
            raw = spec.get(flag, False)
            if not isinstance(raw, bool):
                self.fail(f"{ctx}: '{flag}' must be true or false, got {raw!r}")
                raw = False
            flags[flag] = raw
        nullable_raw = spec.get("nullable")
        if nullable_raw is not None:
            if not isinstance(nullable_raw, bool):
                self.fail(f"{ctx}: 'nullable' must be true or false, got {nullable_raw!r}")
            elif nullable_raw is False:
                flags["not_null"] = True
            elif flags["primary_key"]:
                self.fail(f"{ctx}: a primary key column cannot be nullable")

        if flags["primary_key"] and pk_names:
            self.fail(
                f"{ctx}: primary key is declared twice "
                "(both column-level 'primary_key' and table-level 'primary_key')"
            )
        primary_key = flags["primary_key"] or name in pk_names

        auto_increment = flags["auto_increment"]
        if auto_increment:
            if not primary_key:
                self.fail(f"{ctx}: 'auto_increment' is only allowed on a primary key column")
            elif ctype not in ("integer", "bigint"):
                self.fail(f"{ctx}: 'auto_increment' requires an integer type, got '{ctype}'")

        length: int | None = None
        if "length" in spec:
            if ctype != "varchar":
                self.fail(f"{ctx}: 'length' is only allowed for 'varchar', got type '{ctype}'")
            else:
                length = self.parse_int(spec["length"], f"{ctx}.length")
                if length is not None and length < 1:
                    self.fail(f"{ctx}: 'length' must be at least 1, got {length}")
                    length = None

        precision = 2
        if "precision" in spec:
            if ctype != "decimal":
                self.fail(f"{ctx}: 'precision' is only allowed for 'decimal', got type '{ctype}'")
            else:
                parsed_precision = self.parse_int(spec["precision"], f"{ctx}.precision")
                if parsed_precision is not None:
                    if parsed_precision < 0:
                        self.fail(f"{ctx}: 'precision' must be zero or positive")
                    else:
                        precision = parsed_precision

        min_value, max_value = self.parse_bounds(ctx, ctype, spec.get("min"), spec.get("max"))

        values: tuple[Any, ...] = ()
        if ctype == "enum":
            raw_values = spec.get("values")
            if not isinstance(raw_values, list) or not raw_values:
                self.fail(f"{ctx}: 'enum' requires a non-empty 'values' list")
            elif not all(isinstance(item, str) for item in raw_values):
                self.fail(f"{ctx}: 'values' entries of an enum must be strings")
            else:
                values = tuple(raw_values)
        elif "values" in spec:
            self.fail(f"{ctx}: 'values' is only allowed for 'enum', got type '{ctype}'")

        foreign_key = self.parse_foreign_key(ctx, spec.get("foreign_key"))
        if foreign_key is not None and auto_increment:
            self.fail(f"{ctx}: an auto_increment column cannot be a foreign key")

        return Column(
            name=name,
            type=ctype,
            primary_key=primary_key,
            auto_increment=auto_increment,
            unique=flags["unique"],
            not_null=flags["not_null"] or primary_key,
            length=length,
            precision=precision,
            min=min_value,
            max=max_value,
            values=values,
            foreign_key=foreign_key,
        )

    def parse_bounds(self, ctx: str, ctype: str, raw_min: Any, raw_max: Any) -> tuple[Any, Any]:
        """Validate min/max for the column type and fill in type defaults."""
        if ctype in ("boolean", "varchar", "text", "enum"):
            if raw_min is not None or raw_max is not None:
                self.fail(f"{ctx}: 'min'/'max' are not supported for type '{ctype}'")
            return None, None

        if ctype in ("integer", "bigint", "decimal", "float"):
            default_min, default_max = {
                "integer": (DEFAULT_INT_MIN, DEFAULT_INT_MAX),
                "bigint": (DEFAULT_INT_MIN, DEFAULT_BIGINT_MAX),
                "decimal": (DEFAULT_DECIMAL_MIN, DEFAULT_DECIMAL_MAX),
                "float": (DEFAULT_DECIMAL_MIN, DEFAULT_DECIMAL_MAX),
            }[ctype]
            parse = self.parse_int if ctype in ("integer", "bigint") else self.parse_number
            low = parse(raw_min, f"{ctx}.min") if raw_min is not None else default_min
            high = parse(raw_max, f"{ctx}.max") if raw_max is not None else default_max
            if low is not None and high is not None and low > high:
                self.fail(f"{ctx}: 'min' ({low}) must not be greater than 'max' ({high})")
                return None, None
            return low, high

        # date / datetime
        if ctype == "date":
            default_min, default_max = DEFAULT_DATE_MIN, DEFAULT_DATE_MAX
            parse = self.parse_date
        else:
            default_min, default_max = DEFAULT_DATETIME_MIN, DEFAULT_DATETIME_MAX
            parse = self.parse_datetime
        low = parse(raw_min, f"{ctx}.min") if raw_min is not None else default_min
        high = parse(raw_max, f"{ctx}.max") if raw_max is not None else default_max
        if isinstance(low, date | datetime) and isinstance(high, date | datetime):
            # YAML may hand back a plain date for a datetime column; normalise before comparing.
            if ctype == "datetime" and not isinstance(low, datetime):
                low = datetime(low.year, low.month, low.day)
            if ctype == "datetime" and not isinstance(high, datetime):
                high = datetime(high.year, high.month, high.day)
            if low > high:
                self.fail(f"{ctx}: 'min' ({low}) must not be greater than 'max' ({high})")
                return None, None
        return low, high

    def parse_foreign_key(self, ctx: str, raw: Any) -> ForeignKey | None:
        if raw is None:
            return None
        if not isinstance(raw, Mapping):
            self.fail(f"{ctx}: 'foreign_key' must be a mapping with 'table' and 'column'")
            return None
        unknown = set(raw) - FOREIGN_KEY_KEYS
        if unknown:
            names = ", ".join(sorted(unknown))
            self.fail(f"{ctx}: unknown foreign_key option(s): {names}")
        table, column = raw.get("table"), raw.get("column")
        if not isinstance(table, str) or not table or not isinstance(column, str) or not column:
            self.fail(f"{ctx}: 'foreign_key' requires non-empty string 'table' and 'column'")
            return None
        return ForeignKey(table=table, column=column)

    # -- tables ------------------------------------------------------------
    def parse_table(self, name: Any, spec: Any) -> Table | None:
        if not is_valid_identifier(name):
            self.fail(
                f"table names must be identifiers (letters, digits, underscore), got {name!r}"
            )
            return None
        ctx = f"table '{name}'"
        if not isinstance(spec, Mapping):
            self.fail(f"{ctx}: definition must be a mapping")
            return None
        unknown = set(spec) - TABLE_KEYS
        if unknown:
            self.fail(f"{ctx}: unknown option(s): {_format_unknown(unknown, TABLE_KEYS)}")

        rows: int | None = None
        if "rows" in spec:
            rows = self.parse_int(spec["rows"], f"{ctx}.rows")
            if rows is not None and rows < 1:
                self.fail(f"{ctx}: 'rows' must be at least 1, got {rows}")
                rows = None

        pk_names: list[str] = []
        if "primary_key" in spec:
            raw_pk = spec["primary_key"]
            if (
                not isinstance(raw_pk, list)
                or not raw_pk
                or not all(isinstance(item, str) for item in raw_pk)
            ):
                self.fail(f"{ctx}: 'primary_key' must be a non-empty list of column names")
            elif len(set(raw_pk)) != len(raw_pk):
                self.fail(f"{ctx}: 'primary_key' contains duplicated column names")
            else:
                pk_names = list(raw_pk)

        columns_raw = spec.get("columns")
        if not isinstance(columns_raw, Mapping) or not columns_raw:
            self.fail(f"{ctx}: 'columns' must be a non-empty mapping")
            return None

        columns: list[Column] = []
        for column_name, column_spec in columns_raw.items():
            column = self.parse_column(name, column_name, column_spec, pk_names)
            if column is not None:
                columns.append(column)

        column_names = {column.name for column in columns}
        for pk_name in pk_names:
            if pk_name not in column_names:
                self.fail(f"{ctx}: 'primary_key' refers to unknown column '{pk_name}'")
        if not columns:
            return None

        pk_columns = [column for column in columns if column.primary_key]
        if not pk_columns:
            self.fail(f"{ctx}: table must define a primary key")
            return None
        primary_key = tuple(column.name for column in pk_columns)
        if len(primary_key) > 1 and any(column.auto_increment for column in columns):
            self.fail(f"{ctx}: 'auto_increment' is not supported in a composite primary key")

        return Table(name=name, columns=tuple(columns), primary_key=primary_key, rows=rows)

    # -- schema ------------------------------------------------------------
    def parse(self, data: Any) -> Schema:
        if not isinstance(data, Mapping):
            raise SchemaError("schema must be a YAML mapping with a 'tables' section")
        unknown = set(data) - TOP_KEYS
        if unknown:
            self.fail(f"unknown top-level option(s): {_format_unknown(unknown, TOP_KEYS)}")

        version = 1
        if "version" in data:
            raw_version = data["version"]
            if not _is_int(raw_version) or raw_version != 1:
                self.fail(f"'version' must be 1, got {raw_version!r}")
            else:
                version = raw_version

        seed = data.get("seed")
        if seed is not None and not _is_int(seed):
            self.fail(f"'seed' must be an integer, got {seed!r}")
            seed = None

        tables_raw = data.get("tables")
        tables: dict[str, Table] = {}
        if not isinstance(tables_raw, Mapping) or not tables_raw:
            self.fail("'tables' must be a non-empty mapping")
        else:
            for name, spec in tables_raw.items():
                table = self.parse_table(name, spec)
                if table is not None:
                    tables[name] = table

        self.validate_foreign_keys(tables)
        if self.errors:
            details = "\n".join(f"  - {message}" for message in self.errors)
            raise SchemaError(f"invalid schema:\n{details}")
        return Schema(tables=tables, version=version, seed=seed)

    def validate_foreign_keys(self, tables: Mapping[str, Table]) -> None:
        for table in tables.values():
            for column in table.columns:
                fk = column.foreign_key
                if fk is None:
                    continue
                ctx = f"table '{table.name}', column '{column.name}'"
                target = tables.get(fk.table)
                if target is None:
                    self.fail(f"{ctx}: foreign key references unknown table '{fk.table}'")
                    continue
                target_column = next((c for c in target.columns if c.name == fk.column), None)
                if target_column is None:
                    self.fail(
                        f"{ctx}: foreign key references unknown column '{fk.table}.{fk.column}'"
                    )
                    continue
                if not (target_column.unique or target_column.primary_key):
                    self.fail(
                        f"{ctx}: foreign key must reference a primary key or unique column, "
                        f"but '{fk.table}.{fk.column}' is neither"
                    )
                    continue
                if target_column.primary_key and len(target.primary_key) > 1:
                    self.fail(
                        f"{ctx}: foreign keys cannot reference a composite primary key "
                        f"('{fk.table}.{fk.column}')"
                    )
                    continue
                if not _types_compatible(column.type, target_column.type):
                    self.fail(
                        f"{ctx}: foreign key type '{column.type}' does not match "
                        f"'{fk.table}.{fk.column}' type '{target_column.type}'"
                    )


def _types_compatible(left: str, right: str) -> bool:
    if left == right:
        return True
    return left in ("integer", "bigint") and right in ("integer", "bigint")


def parse_schema(data: Mapping[str, Any]) -> Schema:
    """Validate an already-loaded mapping and build a :class:`Schema`."""
    return _Parser().parse(data)


def parse_yaml(text: str) -> Schema:
    """Parse and validate a YAML schema document."""
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)
    except SchemaError:
        raise
    except yaml.YAMLError as exc:
        raise SchemaError(f"invalid YAML: {exc}") from exc
    return parse_schema(data)


def load_schema(path: str | Path) -> Schema:
    """Read a schema file from disk and validate it."""
    schema_path = Path(path)
    try:
        text = schema_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise SchemaError(f"schema file not found: {schema_path}") from None
    except OSError as exc:
        raise SchemaError(f"cannot read schema file {schema_path}: {exc}") from exc
    return parse_yaml(text)
