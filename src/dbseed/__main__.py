"""Allow running the CLI with ``python -m dbseed``."""

from dbseed.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
