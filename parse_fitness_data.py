#!/usr/bin/env python3
"""Parse Garmin FIT files from sampledata/ and load into DuckDB tables and Excel.

Tables are named {data_type}_{message_type}, e.g. wellness_record, sleep_data_session.
Run: python parse_fitness_data.py
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
from fitparse import FitFile, FitParseError


def get_data_type(filepath: Path) -> str:
    """Derive a data-type label from a file stem.

    e.g. 118779392385_WELLNESS.fit -> 'wellness'
         file_ACTIVITY.fit         -> 'activity'
    """
    stem = filepath.stem
    name_parts = stem.split("_", 1)
    file_type = name_parts[1].lower() if len(name_parts) > 1 else stem.lower()
    return file_type.replace("-", "_").replace(" ", "_")


def parse_fit_file(filepath: Path) -> dict[str, list[dict]]:
    """Parse a FIT file and return rows grouped by message type."""
    messages: dict[str, list[dict]] = {}
    fit = FitFile(str(filepath))
    for msg in fit.get_messages():
        msg_name = msg.name.lower().replace(" ", "_")
        row = {
            (field.name if field.name != "unknown" else f"unknown_{field.def_num}"): field.value
            for field in msg
        }
        if row:
            messages.setdefault(msg_name, []).append(row)
    return messages


def sanitize_columns(df: pd.DataFrame) -> pd.DataFrame:
    df.columns = [
        c.lower().replace(" ", "_").replace("-", "_") for c in df.columns
    ]
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description="Parse a Garmin FIT file into Excel.")
    parser.add_argument("fit_file", type=Path, help="Path to the .fit file to parse")
    args = parser.parse_args()

    filepath: Path = args.fit_file
    if not filepath.is_file():
        print(f"Error: file not found: {filepath}", file=sys.stderr)
        sys.exit(1)
    if filepath.suffix.lower() != ".fit":
        print(f"Error: expected a .fit file, got: {filepath}", file=sys.stderr)
        sys.exit(1)

    excel_file = filepath.with_suffix(".xlsx")
    data_type = get_data_type(filepath)
    print(f"Parsing: {filepath}  (type: {data_type})")

    try:
        messages = parse_fit_file(filepath)
    except FitParseError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    sheets: dict[str, pd.DataFrame] = {}
    for msg_type, rows in messages.items():
        table_name = f"{data_type}_{msg_type}"
        df = sanitize_columns(pd.DataFrame(rows))
        print(f"  -> {table_name}: {len(df)} rows")
        sheet_name = table_name[-31:] if len(table_name) > 31 else table_name
        if sheet_name in sheets:
            sheet_name = sheet_name[:-3] + f"_{len(sheets)}"
        sheets[sheet_name] = df

    if sheets:
        with pd.ExcelWriter(excel_file, engine="openpyxl") as writer:
            for sheet_name, df in sheets.items():
                df.to_excel(writer, sheet_name=sheet_name, index=False)
        print(f"\nExcel    : {excel_file}  ({len(sheets)} sheets)")


if __name__ == "__main__":
    main()
