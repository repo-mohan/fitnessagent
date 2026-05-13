#!/usr/bin/env python3
"""
Garmin Wellness FIT File Analyser
==================================
Processes one or more Garmin monitoring_b wellness files (exported as .xlsx via
tools such as python-fitparse + pandas). Produces a curated JSON insights file
and a summary CSV per file, plus an aggregate CSV when multiple files are given.

Usage:
    python garmin_wellness_analyser.py file1.xlsx [file2.xlsx ...]
    python garmin_wellness_analyser.py --dir /path/to/folder
    python garmin_wellness_analyser.py --dir /path/to/folder --output /path/to/results

Output (per file):
    <filename>_insights.json   – curated metrics
    <filename>_hr_timeline.csv – timestamped heart rate series
    <filename>_stress_timeline.csv – timestamped valid stress series

Output (aggregate, when >1 file):
    aggregate_wellness.csv     – one row per file with key daily metrics
"""

import argparse
import json
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", category=UserWarning)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
GARMIN_EPOCH_OFFSET = 631065600  # seconds between 1970-01-01 and 1989-12-31 UTC

STRESS_BUCKETS = {
    "resting":  (0,  25),
    "low":      (26, 50),
    "medium":   (51, 75),
    "high":     (76, 100),
}

INTENSITY_LABELS = {
    0: "none",
    1: "active",
    2: "activity_class",
    3: "sedentary",
    4: "light",
    5: "moderate",
    6: "vigorous",
}


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

def garmin_ts_to_datetime(local_ts: int, ts16: float, prev_ts16: float | None,
                           rollover_offset: int) -> tuple[datetime, int]:
    """
    Reconstruct a full datetime from a 16-bit Garmin timestamp offset.

    Garmin stores HR samples using a 16-bit modular offset (seconds) relative
    to a base derived from local_timestamp in monitoring_info_mesgs.

    Returns (datetime, updated_rollover_offset).
    """
    ts16 = int(ts16)
    if prev_ts16 is not None and ts16 < int(prev_ts16):
        rollover_offset += 65536
    base = local_ts - (local_ts % 65536)
    full_local = base + ts16 + rollover_offset
    unix_ts = full_local + GARMIN_EPOCH_OFFSET
    return datetime.utcfromtimestamp(unix_ts).replace(tzinfo=timezone.utc), rollover_offset


# ---------------------------------------------------------------------------
# Sheet extractors
# ---------------------------------------------------------------------------

def extract_file_metadata(sheets: dict) -> dict:
    """Pull device identity and file type from file_id_mesgs."""
    if "file_id_mesgs" not in sheets:
        return {}
    row = sheets["file_id_mesgs"].iloc[0]
    return {
        "device":          str(row.get("garmin_product", "unknown")),
        "manufacturer":    str(row.get("manufacturer", "unknown")),
        "product_id":      int(row.get("product", 0)),
        "serial_number":   int(row.get("serial_number", 0)),
        "software_version": float(sheets["software_mesgs"].iloc[0]["version"])
                            if "software_mesgs" in sheets else None,
        "file_type":       str(row.get("type", "unknown")),
        "file_created_utc": pd.Timestamp(row["time_created"]).isoformat()
                            if pd.notna(row.get("time_created")) else None,
    }


def extract_calibration(sheets: dict) -> dict:
    """Extract cycles-to-distance and cycles-to-calorie factors."""
    if "monitoring_info_mesgs" not in sheets:
        return {}
    row = sheets["monitoring_info_mesgs"].iloc[0]
    activity_types = [a.strip() for a in str(row.get("activity_type", "")).split(",")]
    c2d = [float(x) for x in str(row.get("cycles_to_distance", "0")).split(",")]
    c2c = [float(x) for x in str(row.get("cycles_to_calories", "0")).split(",")]
    cal = {
        "resting_metabolic_rate_kcal": int(row.get("resting_metabolic_rate", 0)),
        "local_timestamp_raw":         int(row.get("local_timestamp", 0)),
        "activity_calibration":        {
            a: {"meters_per_cycle": c2d[i] if i < len(c2d) else None,
                "kcal_per_cycle":   c2c[i] if i < len(c2c) else None}
            for i, a in enumerate(activity_types)
        },
    }
    return cal


def extract_resting_hr(sheets: dict) -> dict:
    """Extract resting heart rate snapshots."""
    if "monitoring_hr_data_mesgs" not in sheets:
        return {}
    df = sheets["monitoring_hr_data_mesgs"]
    snapshots = []
    for _, row in df.iterrows():
        snapshots.append({
            "timestamp":                    pd.Timestamp(row["timestamp"]).isoformat(),
            "resting_heart_rate_bpm":       int(row["resting_heart_rate"]),
            "current_day_resting_hr_bpm":   int(row["current_day_resting_heart_rate"]),
        })
    result = {"snapshots": snapshots}
    if snapshots:
        result["final_resting_hr_bpm"] = snapshots[-1]["resting_heart_rate_bpm"]
        result["final_current_day_resting_hr_bpm"] = snapshots[-1]["current_day_resting_hr_bpm"]
    return result


def extract_hr_timeline(sheets: dict, local_ts: int) -> pd.DataFrame:
    """
    Reconstruct the full heart rate timeline from monitoring_mesgs.
    HR readings use 16-bit timestamp offsets that need decoding.
    Returns a DataFrame with columns: timestamp, heart_rate_bpm.
    """
    if "monitoring_mesgs" not in sheets:
        return pd.DataFrame(columns=["timestamp", "heart_rate_bpm"])

    mon = sheets["monitoring_mesgs"]
    hr_rows = mon[mon["timestamp_16"].notna() & mon["heart_rate"].notna()].copy()

    if hr_rows.empty:
        return pd.DataFrame(columns=["timestamp", "heart_rate_bpm"])

    timestamps = []
    rollover = 0
    prev_ts16 = None

    for ts16 in hr_rows["timestamp_16"]:
        dt, rollover = garmin_ts_to_datetime(local_ts, ts16, prev_ts16, rollover)
        timestamps.append(dt)
        prev_ts16 = ts16

    return pd.DataFrame({
        "timestamp":       pd.DatetimeIndex(timestamps),
        "heart_rate_bpm":  hr_rows["heart_rate"].values.astype(float),
    })


def extract_activity_summary(sheets: dict) -> dict:
    """
    Aggregate activity intervals from monitoring_mesgs.
    Returns totals by activity type and sedentary time.
    """
    if "monitoring_mesgs" not in sheets:
        return {}

    mon = sheets["monitoring_mesgs"]
    summary_rows = mon[mon["activity_type"].notna() & mon["timestamp"].notna()].copy()

    if summary_rows.empty:
        return {}

    window_start = summary_rows["timestamp"].min()
    window_end   = summary_rows["timestamp"].max()
    window_mins  = (window_end - window_start).total_seconds() / 60

    by_type = {}
    for act_type, grp in summary_rows.groupby("activity_type"):
        by_type[str(act_type)] = {
            "interval_count":      int(len(grp)),
            "total_steps":         int(grp["steps"].sum(skipna=True)),
            "total_distance_m":    round(float(grp["distance"].sum(skipna=True)), 2),
            "total_active_time_s": int(grp["active_time"].sum(skipna=True)),
            "total_calories_kcal": round(float(grp["active_calories"].sum(skipna=True)), 1),
        }

    totals = {
        "monitoring_window_start":    pd.Timestamp(window_start).isoformat(),
        "monitoring_window_end":      pd.Timestamp(window_end).isoformat(),
        "monitoring_duration_minutes": round(window_mins, 1),
        "total_steps":                sum(v["total_steps"]        for v in by_type.values()),
        "total_distance_m":           round(sum(v["total_distance_m"]    for v in by_type.values()), 2),
        "total_active_calories_kcal": round(sum(v["total_calories_kcal"] for v in by_type.values()), 1),
        "sedentary_interval_count":   by_type.get("sedentary", {}).get("interval_count", 0),
        "by_activity_type":           by_type,
    }
    return totals


def extract_stress_summary(sheets: dict) -> tuple[dict, pd.DataFrame]:
    """
    Analyse stress levels. Negative values indicate off-wrist / no HRV signal.
    Returns (summary_dict, valid_stress_dataframe).
    """
    if "stress_level_mesgs" not in sheets:
        return {}, pd.DataFrame()

    df = sheets["stress_level_mesgs"].copy()
    total = len(df)
    valid = df[df["stress_level_value"] >= 0].copy()
    off_wrist = df[df["stress_level_value"] < 0]

    if valid.empty:
        return {"total_readings": total, "valid_readings": 0,
                "off_wrist_readings": len(off_wrist)}, pd.DataFrame()

    vals = valid["stress_level_value"]

    bucket_counts = {}
    for name, (lo, hi) in STRESS_BUCKETS.items():
        bucket_counts[f"pct_{name}"] = round(
            len(vals[(vals >= lo) & (vals <= hi)]) / len(vals) * 100, 1)

    # Find sustained low-stress windows (possible deep rest)
    valid = valid.sort_values("stress_level_time").reset_index(drop=True)
    valid["low_stress"] = valid["stress_level_value"] <= 25
    # Group consecutive low-stress readings
    valid["group"] = (valid["low_stress"] != valid["low_stress"].shift()).cumsum()
    low_groups = valid[valid["low_stress"]].groupby("group")
    deep_rest_windows = []
    for _, g in low_groups:
        if len(g) >= 3:  # at least ~6 minutes of low stress
            deep_rest_windows.append({
                "start": pd.Timestamp(g["stress_level_time"].iloc[0]).isoformat(),
                "end":   pd.Timestamp(g["stress_level_time"].iloc[-1]).isoformat(),
                "duration_minutes": round(
                    (g["stress_level_time"].iloc[-1] -
                     g["stress_level_time"].iloc[0]).total_seconds() / 60, 1),
                "mean_stress": round(float(g["stress_level_value"].mean()), 1),
            })

    summary = {
        "total_readings":         total,
        "valid_readings":         int(len(valid)),
        "off_wrist_readings":     int(len(off_wrist)),
        "mean_stress":            round(float(vals.mean()), 1),
        "min_stress":             int(vals.min()),
        "max_stress":             int(vals.max()),
        "std_stress":             round(float(vals.std()), 1),
        "bucket_distribution":    bucket_counts,
        "deep_rest_windows":      deep_rest_windows,
        "deep_rest_window_count": len(deep_rest_windows),
    }

    stress_df = valid[["stress_level_time", "stress_level_value"]].rename(
        columns={"stress_level_time": "timestamp",
                 "stress_level_value": "stress_score"})
    return summary, stress_df


def extract_hr_summary(hr_df: pd.DataFrame) -> dict:
    """Compute summary statistics from the reconstructed HR timeline."""
    if hr_df.empty:
        return {}

    bpm = hr_df["heart_rate_bpm"]
    return {
        "total_readings":    int(len(bpm)),
        "mean_bpm":          round(float(bpm.mean()), 1),
        "min_bpm":           int(bpm.min()),
        "max_bpm":           int(bpm.max()),
        "std_bpm":           round(float(bpm.std()), 1),
        "pct_below_60_bpm":  round(float((bpm < 60).sum() / len(bpm) * 100), 1),
        "pct_60_80_bpm":     round(float(((bpm >= 60) & (bpm <= 80)).sum() / len(bpm) * 100), 1),
        "pct_above_80_bpm":  round(float((bpm > 80).sum() / len(bpm) * 100), 1),
    }


def extract_events(sheets: dict) -> dict:
    """Analyse auto-detected activity transitions."""
    if "event_mesgs" not in sheets:
        return {}

    ev = sheets["event_mesgs"].copy()
    ev = ev.sort_values("timestamp")

    transitions = []
    for _, row in ev.iterrows():
        transitions.append({
            "timestamp":           pd.Timestamp(row["timestamp"]).isoformat(),
            "detected_activity":   str(row.get("activity_type", "")),
            "event_type":          str(row.get("event_type", "")),
        })

    # Count sedentary→movement and movement→sedentary transitions
    sedentary_to_movement = sum(
        1 for t in transitions if t["detected_activity"] != "sedentary")
    movement_durations = []

    ev_sorted = ev.reset_index(drop=True)
    i = 0
    while i < len(ev_sorted) - 1:
        row = ev_sorted.iloc[i]
        next_row = ev_sorted.iloc[i + 1]
        if str(row.get("activity_type", "")) == "generic":
            duration_s = (next_row["timestamp"] - row["timestamp"]).total_seconds()
            movement_durations.append(duration_s)
        i += 1

    return {
        "total_transitions":                  len(transitions),
        "movement_episodes":                  sedentary_to_movement,
        "mean_movement_duration_seconds":     round(float(np.mean(movement_durations)), 1)
                                              if movement_durations else 0,
        "max_movement_duration_seconds":      int(max(movement_durations))
                                              if movement_durations else 0,
        "transitions":                        transitions,
    }


# ---------------------------------------------------------------------------
# Insight generation
# ---------------------------------------------------------------------------

def derive_insights(insights: dict) -> list[dict]:
    """
    Apply heuristic rules to produce human-readable insight messages.
    Each insight has: category, level (info/warn/alert), message.
    """
    flags = []

    rhr = insights.get("resting_hr", {})
    final_rhr = rhr.get("final_resting_hr_bpm")
    if final_rhr:
        if final_rhr > 80:
            flags.append({"category": "heart_rate", "level": "alert",
                          "message": f"Resting HR {final_rhr} bpm is elevated (>80). Consider checking stress, hydration, or recent activity load."})
        elif final_rhr < 50:
            flags.append({"category": "heart_rate", "level": "info",
                          "message": f"Resting HR {final_rhr} bpm is very low — typical in trained athletes but worth monitoring."})
        else:
            flags.append({"category": "heart_rate", "level": "info",
                          "message": f"Resting HR {final_rhr} bpm is within normal range."})

    hr_stats = insights.get("heart_rate_stats", {})
    if hr_stats.get("max_bpm", 0) > 110:
        flags.append({"category": "heart_rate", "level": "warn",
                      "message": f"Peak HR of {hr_stats['max_bpm']} bpm during monitoring window — check for brief arousal events."})

    stress = insights.get("stress", {})
    mean_stress = stress.get("mean_stress")
    if mean_stress is not None:
        if mean_stress > 60:
            flags.append({"category": "stress", "level": "alert",
                          "message": f"Mean stress of {mean_stress} is high. Persistent high stress during sleep/rest may indicate poor recovery."})
        elif mean_stress > 40:
            flags.append({"category": "stress", "level": "warn",
                          "message": f"Mean stress of {mean_stress} is moderate — some rest disruption likely."})
        else:
            flags.append({"category": "stress", "level": "info",
                          "message": f"Mean stress of {mean_stress} indicates good rest quality."})

    max_stress = stress.get("max_stress")
    if max_stress and max_stress >= 75:
        flags.append({"category": "stress", "level": "warn",
                      "message": f"Peak stress reached {max_stress} — correlate with HR spike to identify arousal events."})

    off_wrist = stress.get("off_wrist_readings", 0)
    total_stress = stress.get("total_readings", 1)
    off_wrist_pct = off_wrist / total_stress * 100 if total_stress else 0
    if off_wrist_pct > 20:
        flags.append({"category": "data_quality", "level": "warn",
                      "message": f"{off_wrist_pct:.0f}% of stress readings are off-wrist — consider tightening the watch band for overnight wear."})

    activity = insights.get("activity", {})
    steps = activity.get("total_steps", 0)
    if steps > 0:
        flags.append({"category": "activity", "level": "info",
                      "message": f"{steps} steps recorded during monitoring window (early morning or pre-sleep movement)."})

    rmr = insights.get("calibration", {}).get("resting_metabolic_rate_kcal")
    if rmr:
        flags.append({"category": "metabolism", "level": "info",
                      "message": f"Device-estimated resting metabolic rate: {rmr} kcal/day."})

    deep_rest = stress.get("deep_rest_window_count", 0)
    if deep_rest == 0:
        flags.append({"category": "recovery", "level": "warn",
                      "message": "No sustained low-stress windows detected — may indicate fragmented or light sleep during this period."})
    else:
        flags.append({"category": "recovery", "level": "info",
                      "message": f"{deep_rest} sustained low-stress window(s) detected — indicates periods of deep rest or recovery."})

    return flags


# ---------------------------------------------------------------------------
# Main file processor
# ---------------------------------------------------------------------------

def process_file(filepath: Path, output_dir: Path) -> dict | None:
    """
    Process a single wellness .xlsx file.
    Returns a flat dict of key metrics suitable for aggregate CSV.
    """
    print(f"\n→ Processing: {filepath.name}")

    try:
        sheets = pd.read_excel(filepath, sheet_name=None)
    except Exception as e:
        print(f"  ERROR reading file: {e}")
        return None

    if "monitoring_info_mesgs" not in sheets:
        print("  SKIP: missing monitoring_info_mesgs — not a wellness/monitoring file")
        return None

    local_ts = int(sheets["monitoring_info_mesgs"]["local_timestamp"].iloc[0])

    # --- Extract all components ---
    metadata    = extract_file_metadata(sheets)
    calibration = extract_calibration(sheets)
    resting_hr  = extract_resting_hr(sheets)
    activity    = extract_activity_summary(sheets)
    stress_summary, stress_df = extract_stress_summary(sheets)
    hr_df       = extract_hr_timeline(sheets, local_ts)
    hr_stats    = extract_hr_summary(hr_df)
    events      = extract_events(sheets)

    # --- Compile insights object ---
    insights = {
        "source_file":      filepath.name,
        "processed_at_utc": datetime.utcnow().replace(tzinfo=timezone.utc).isoformat(),
        "metadata":         metadata,
        "calibration":      calibration,
        "resting_hr":       resting_hr,
        "heart_rate_stats": hr_stats,
        "activity":         activity,
        "stress":           stress_summary,
        "events":           events,
        "insights":         derive_insights({
            "metadata":         metadata,
            "calibration":      calibration,
            "resting_hr":       resting_hr,
            "heart_rate_stats": hr_stats,
            "activity":         activity,
            "stress":           stress_summary,
        }),
    }

    # --- Write outputs ---
    stem = filepath.stem
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / f"{stem}_insights.json"
    with open(json_path, "w") as f:
        json.dump(insights, f, indent=2, default=str)
    print(f"  ✓ Insights: {json_path.name}")

    if not hr_df.empty:
        hr_path = output_dir / f"{stem}_hr_timeline.csv"
        hr_df.to_csv(hr_path, index=False)
        print(f"  ✓ HR timeline: {hr_path.name} ({len(hr_df)} rows)")

    if not stress_df.empty:
        stress_path = output_dir / f"{stem}_stress_timeline.csv"
        stress_df.to_csv(stress_path, index=False)
        print(f"  ✓ Stress timeline: {stress_path.name} ({len(stress_df)} rows)")

    # --- Return flat row for aggregate CSV ---
    act = activity
    return {
        "file":                        filepath.name,
        "date":                        act.get("monitoring_window_start", "")[:10],
        "device":                      metadata.get("device"),
        "monitoring_start":            act.get("monitoring_window_start"),
        "monitoring_end":              act.get("monitoring_window_end"),
        "monitoring_duration_min":     act.get("monitoring_duration_minutes"),
        "total_steps":                 act.get("total_steps"),
        "total_distance_m":            act.get("total_distance_m"),
        "total_active_calories_kcal":  act.get("total_active_calories_kcal"),
        "sedentary_intervals":         act.get("sedentary_interval_count"),
        "resting_metabolic_rate_kcal": calibration.get("resting_metabolic_rate_kcal"),
        "final_resting_hr_bpm":        resting_hr.get("final_resting_hr_bpm"),
        "final_current_day_rhr_bpm":   resting_hr.get("final_current_day_resting_hr_bpm"),
        "hr_mean_bpm":                 hr_stats.get("mean_bpm"),
        "hr_min_bpm":                  hr_stats.get("min_bpm"),
        "hr_max_bpm":                  hr_stats.get("max_bpm"),
        "hr_std_bpm":                  hr_stats.get("std_bpm"),
        "hr_pct_below_60":             hr_stats.get("pct_below_60_bpm"),
        "stress_valid_readings":       stress_summary.get("valid_readings"),
        "stress_off_wrist_readings":   stress_summary.get("off_wrist_readings"),
        "stress_mean":                 stress_summary.get("mean_stress"),
        "stress_min":                  stress_summary.get("min_stress"),
        "stress_max":                  stress_summary.get("max_stress"),
        "stress_pct_resting":          stress_summary.get("bucket_distribution", {}).get("pct_resting"),
        "stress_pct_low":              stress_summary.get("bucket_distribution", {}).get("pct_low"),
        "stress_pct_medium":           stress_summary.get("bucket_distribution", {}).get("pct_medium"),
        "stress_pct_high":             stress_summary.get("bucket_distribution", {}).get("pct_high"),
        "deep_rest_windows":           stress_summary.get("deep_rest_window_count"),
        "movement_episodes":           events.get("movement_episodes"),
        "mean_movement_duration_s":    events.get("mean_movement_duration_seconds"),
        "insight_levels":              ",".join(i["level"] for i in insights["insights"]),
        "alert_count":                 sum(1 for i in insights["insights"] if i["level"] == "alert"),
        "warn_count":                  sum(1 for i in insights["insights"] if i["level"] == "warn"),
    }


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Analyse Garmin wellness FIT files exported as .xlsx")
    parser.add_argument("files", nargs="*",
                        help="One or more .xlsx files to process")
    parser.add_argument("--dir", type=str, default=None,
                        help="Directory to scan for .xlsx files")
    parser.add_argument("--output", type=str, default="wellness_output",
                        help="Output directory (default: wellness_output)")
    args = parser.parse_args()

    # Collect file list
    file_paths = [Path(f) for f in args.files]
    if args.dir:
        scan_dir = Path(args.dir)
        file_paths += sorted(scan_dir.glob("*.xlsx"))

    if not file_paths:
        parser.print_help()
        sys.exit(1)

    output_dir = Path(args.output)
    print(f"Output directory: {output_dir.resolve()}")
    print(f"Files to process: {len(file_paths)}")

    aggregate_rows = []
    for fp in file_paths:
        if not fp.exists():
            print(f"  SKIP: {fp} not found")
            continue
        row = process_file(fp, output_dir)
        if row:
            aggregate_rows.append(row)

    if len(aggregate_rows) > 1:
        agg_path = output_dir / "aggregate_wellness.csv"
        agg_df = pd.DataFrame(aggregate_rows)
        agg_df = agg_df.sort_values("date")
        agg_df.to_csv(agg_path, index=False)
        print(f"\n✓ Aggregate CSV: {agg_path} ({len(agg_df)} files)")

        # Print a quick trend summary
        print("\n── Trend summary ──────────────────────────────")
        cols = ["date", "total_steps", "hr_mean_bpm",
                "stress_mean", "final_resting_hr_bpm", "deep_rest_windows"]
        available = [c for c in cols if c in agg_df.columns]
        print(agg_df[available].to_string(index=False))

    elif aggregate_rows:
        row = aggregate_rows[0]
        print("\n── Quick summary ───────────────────────────────")
        for k, v in row.items():
            if v is not None and k not in ("insight_levels",):
                print(f"  {k:<38} {v}")

    print("\nDone.")


if __name__ == "__main__":
    main()
