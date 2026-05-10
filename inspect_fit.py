#!/usr/bin/env python3
"""Inspect the schema of a Garmin FIT file.

Usage: python inspect_fit.py <path/to/file.fit>
"""

import sys
from collections import defaultdict
from pathlib import Path

from fitparse import FitFile, FitParseError


def inspect(path: Path) -> None:
    try:
        ff = FitFile(str(path))
    except FitParseError as e:
        print(f"Error reading {path}: {e}", file=sys.stderr)
        sys.exit(1)

    # Collect field names and observed Python types per message type
    schema: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    row_counts: dict[str, int] = defaultdict(int)

    for msg in ff.get_messages():
        mname = msg.name
        row_counts[mname] += 1
        for field in msg:
            if field.value is not None:
                schema[mname][field.name].add(type(field.value).__name__)

    print(f"File : {path}")
    print(f"Messages: {len(schema)} unique types, {sum(row_counts.values())} total rows\n")

    for mname in sorted(schema):
        fields = schema[mname]
        print(f"  [{mname}]  ({row_counts[mname]} row{'s' if row_counts[mname] != 1 else ''})")
        for fname in sorted(fields):
            types = ", ".join(sorted(fields[fname]))
            print(f"    {fname:<40} {types}")
        print()


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: python inspect_fit.py <file.fit>", file=sys.stderr)
        sys.exit(1)

    path = Path(sys.argv[1])
    if not path.exists():
        print(f"File not found: {path}", file=sys.stderr)
        sys.exit(1)

    inspect(path)


if __name__ == "__main__":
    main()
