"""Exception hierarchy shared by all dbseed modules."""

from __future__ import annotations


class DbseedError(Exception):
    """Base class for every error raised deliberately by dbseed."""


class SchemaError(DbseedError):
    """Raised when a schema definition is malformed or inconsistent."""


class GenerationError(DbseedError):
    """Raised when data cannot be generated while respecting the schema constraints."""
