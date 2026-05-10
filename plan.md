# Fitness Data Pipeline — Implementation Plan

## Overview

Parse binary Garmin FIT files from the `sampledata/` folder and load the extracted
records into a local DuckDB database, with one table per (file-type × message-type)
combination.

---

## Sample Data

| File | Data Type | Description |
|------|-----------|-------------|
| `118779392385_WELLNESS.fit` | WELLNESS | Daily activity totals (steps, calories, activity) |
| `118779395423_METRICS.fit` | METRICS | Health metrics (resting metabolic rate, device info) |
| `118779404446_SLEEP_DATA.fit` | SLEEP_DATA | Sleep stages and duration |

All files are binary FIT (Flexible and Interoperable Data Transfer) format — a
Garmin standard. Parsing requires the `fitparse` library.

---

## Dependencies

```
fitparse   # FIT file binary parser
duckdb     # In-process analytical database
pandas     # DataFrame intermediary for DuckDB ingestion
```

---

## Table Design

Each FIT file contains multiple **message types** (e.g. `record`, `session`,
`device_info`, `file_id`). Tables are named:

```
{data_type}_{message_type}
```

Examples from the three sample files:

| Table Name | Source File | Message Type |
|------------|-------------|--------------|
| `wellness_record` | WELLNESS.fit | per-second/per-minute activity records |
| `wellness_session` | WELLNESS.fit | session summary |
| `wellness_device_info` | WELLNESS.fit | device metadata |
| `wellness_file_id` | WELLNESS.fit | file header info |
| `metrics_record` | METRICS.fit | health metric records |
| `metrics_file_id` | METRICS.fit | file header info |
| `sleep_data_record` | SLEEP_DATA.fit | sleep stage records |
| `sleep_data_session` | SLEEP_DATA.fit | sleep session summary |

> Actual tables depend on the messages present in each file. The script
> discovers and creates them dynamically.

---

## Implementation Steps

### Step 1 — Install dependencies
```bash
pip install fitparse duckdb pandas
```

### Step 2 — Parse FIT files (`parse_fitness_data.py`)

1. Scan `sampledata/` for `*.fit` files
2. Extract the **data type** from the filename (e.g. `WELLNESS` from `..._WELLNESS.fit`)
3. For each file, use `fitparse.FitFile` to iterate over all messages
4. Group rows by message type: `{ message_type: [{ field: value, ... }] }`

### Step 3 — Load into DuckDB

1. Connect to (or create) `fitness.duckdb`
2. For each (data_type, message_type) group:
   - Convert rows to a Pandas DataFrame
   - Sanitize column names (lowercase, replace spaces/dashes with underscores)
   - `CREATE OR REPLACE TABLE {table_name} AS SELECT * FROM df`
3. Print a summary of tables created and row counts

### Step 4 — Verify

```python
import duckdb
conn = duckdb.connect("fitness.duckdb")
conn.execute("SHOW TABLES").fetchdf()
```

---

## Output

- **Database file:** `fitness.duckdb`
- **Tables:** one per (file-type, message-type) pair discovered at parse time
- **Schema:** inferred from actual FIT message fields (dynamic, no hard-coded columns)

---

## How to Run

```bash
pip install -r requirements.txt
python parse_fitness_data.py
```

---

## Key Fields (from `automate_consts.py` reference)

| Field | Description |
|-------|-------------|
| `timestamp` | UTC timestamp (converted to local) |
| `timestamp_16` | 16-bit compressed timestamp |
| `steps` | Step count |
| `distance` | Distance covered |
| `active_calories` | Active calories burned |
| `activity_type` | Type of activity |
| `heart_rate` | Heart rate (bpm) |
| `resting_metabolic_rate` | Resting metabolic rate |
| `manufacturer` / `garmin_product` | Device identification |
| `serial_number` | Device serial number |
