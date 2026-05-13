#!/usr/bin/env python3
"""
Garmin Wellness FIT Analyser
=============================
Parses Garmin wellness .fit files directly and produces per-file and aggregate reports.

Output per file:
    <stem>_insights.json        – curated metrics (machine-readable)
    <stem>_hr_timeline.csv      – heart-rate time series
    <stem>_stress_timeline.csv  – stress time series
    <stem>_report.html          – human-readable HTML report

Output aggregate (when >1 file):
    aggregate_wellness.csv      – one row per file with key daily metrics
    aggregate_report.html       – multi-day period analysis + trend report

Usage:
    python garmin_fit_analyser.py file1.fit [file2.fit ...]
    python garmin_fit_analyser.py --dir /path/to/fitfiles
    python garmin_fit_analyser.py --dir /path/to/fitfiles --output /path/to/results
"""

import argparse
import datetime
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from garmin_fit_sdk import Decoder, Stream

warnings.filterwarnings("ignore", category=UserWarning)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
GARMIN_EPOCH_OFFSET = 631065600  # seconds between 1970-01-01 and 1989-12-31 UTC

STRESS_BUCKETS = {
    "resting": (0,  25),
    "low":     (26, 50),
    "medium":  (51, 75),
    "high":    (76, 100),
}


# ---------------------------------------------------------------------------
# FIT file parsing
# ---------------------------------------------------------------------------

def _normalize_rows(records: list) -> list:
    """Flatten record dicts: stringify lists, strip tz from datetimes."""
    rows = []
    for rec in records:
        row = {}
        for k, v in rec.items():
            if isinstance(v, list):
                row[str(k)] = ", ".join(str(i) for i in v)
            elif isinstance(v, datetime.datetime) and v.tzinfo is not None:
                row[str(k)] = v.replace(tzinfo=None)
            else:
                row[str(k)] = v
        rows.append(row)
    return rows


def parse_fit_to_sheets(filepath: Path) -> dict | None:
    """
    Decode a .fit file and return {message_type: DataFrame},
    matching the sheet structure expected by the extractor functions.
    """
    stream = Stream.from_file(str(filepath))
    decoder = Decoder(stream)
    messages, errors = decoder.read()
    if errors:
        print(f"  WARN decode errors: {errors}")

    sheets = {}
    for msg_type, records in messages.items():
        if not isinstance(records, list) or not records:
            continue
        rows = _normalize_rows(records)
        sheets[str(msg_type)] = pd.DataFrame(rows)
    return sheets


# ---------------------------------------------------------------------------
# Timestamp helpers
# ---------------------------------------------------------------------------

def _garmin_ts_to_datetime(
    local_ts: int, ts16: float, prev_ts16: float | None, rollover_offset: int
) -> tuple[datetime.datetime, int]:
    ts16 = int(ts16)
    if prev_ts16 is not None and ts16 < int(prev_ts16):
        rollover_offset += 65536
    base     = local_ts - (local_ts % 65536)
    full_local = base + ts16 + rollover_offset
    unix_ts  = full_local + GARMIN_EPOCH_OFFSET
    return (
        datetime.datetime.utcfromtimestamp(unix_ts).replace(tzinfo=datetime.timezone.utc),
        rollover_offset,
    )


# ---------------------------------------------------------------------------
# Sheet extractors
# ---------------------------------------------------------------------------

def extract_file_metadata(sheets: dict) -> dict:
    if "file_id_mesgs" not in sheets:
        return {}
    row = sheets["file_id_mesgs"].iloc[0]
    sw_version = None
    if "software_mesgs" in sheets and not sheets["software_mesgs"].empty:
        try:
            sw_version = float(sheets["software_mesgs"].iloc[0]["version"])
        except (KeyError, ValueError, TypeError):
            pass
    return {
        "device":           str(row.get("garmin_product", "unknown")),
        "manufacturer":     str(row.get("manufacturer", "unknown")),
        "product_id":       int(row.get("product", 0)),
        "serial_number":    int(row.get("serial_number", 0)),
        "software_version": sw_version,
        "file_type":        str(row.get("type", "unknown")),
        "file_created_utc": pd.Timestamp(row["time_created"]).isoformat()
                            if pd.notna(row.get("time_created")) else None,
    }


def extract_calibration(sheets: dict) -> dict:
    if "monitoring_info_mesgs" not in sheets:
        return {}
    row = sheets["monitoring_info_mesgs"].iloc[0]
    activity_types = [a.strip() for a in str(row.get("activity_type", "")).split(",")]
    c2d = [float(x) for x in str(row.get("cycles_to_distance", "0")).split(",")]
    c2c = [float(x) for x in str(row.get("cycles_to_calories", "0")).split(",")]
    return {
        "resting_metabolic_rate_kcal": int(row.get("resting_metabolic_rate", 0)),
        "local_timestamp_raw":         int(row.get("local_timestamp", 0)),
        "activity_calibration": {
            a: {
                "meters_per_cycle": c2d[i] if i < len(c2d) else None,
                "kcal_per_cycle":   c2c[i] if i < len(c2c) else None,
            }
            for i, a in enumerate(activity_types)
        },
    }


def extract_resting_hr(sheets: dict) -> dict:
    if "monitoring_hr_data_mesgs" not in sheets:
        return {}
    df = sheets["monitoring_hr_data_mesgs"]
    snapshots = []
    for _, row in df.iterrows():
        snapshots.append({
            "timestamp":                  pd.Timestamp(row["timestamp"]).isoformat(),
            "resting_heart_rate_bpm":     int(row["resting_heart_rate"]),
            "current_day_resting_hr_bpm": int(row["current_day_resting_heart_rate"]),
        })
    result = {"snapshots": snapshots}
    if snapshots:
        result["final_resting_hr_bpm"]             = snapshots[-1]["resting_heart_rate_bpm"]
        result["final_current_day_resting_hr_bpm"] = snapshots[-1]["current_day_resting_hr_bpm"]
    return result


def extract_hr_timeline(sheets: dict, local_ts: int) -> pd.DataFrame:
    if "monitoring_mesgs" not in sheets:
        return pd.DataFrame(columns=["timestamp", "heart_rate_bpm"])

    mon     = sheets["monitoring_mesgs"]
    hr_rows = mon[mon["timestamp_16"].notna() & mon["heart_rate"].notna()].copy()
    if hr_rows.empty:
        return pd.DataFrame(columns=["timestamp", "heart_rate_bpm"])

    timestamps, rollover, prev_ts16 = [], 0, None
    for ts16 in hr_rows["timestamp_16"]:
        dt, rollover = _garmin_ts_to_datetime(local_ts, ts16, prev_ts16, rollover)
        timestamps.append(dt)
        prev_ts16 = ts16

    return pd.DataFrame({
        "timestamp":      pd.DatetimeIndex(timestamps),
        "heart_rate_bpm": hr_rows["heart_rate"].values.astype(float),
    })


def extract_activity_summary(sheets: dict) -> dict:
    if "monitoring_mesgs" not in sheets:
        return {}

    mon          = sheets["monitoring_mesgs"]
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

    return {
        "monitoring_window_start":     pd.Timestamp(window_start).isoformat(),
        "monitoring_window_end":       pd.Timestamp(window_end).isoformat(),
        "monitoring_duration_minutes": round(window_mins, 1),
        "total_steps":                 sum(v["total_steps"]        for v in by_type.values()),
        "total_distance_m":            round(sum(v["total_distance_m"]    for v in by_type.values()), 2),
        "total_active_calories_kcal":  round(sum(v["total_calories_kcal"] for v in by_type.values()), 1),
        "sedentary_interval_count":    by_type.get("sedentary", {}).get("interval_count", 0),
        "by_activity_type":            by_type,
    }


def extract_stress_summary(sheets: dict) -> tuple[dict, pd.DataFrame]:
    if "stress_level_mesgs" not in sheets:
        return {}, pd.DataFrame()

    df        = sheets["stress_level_mesgs"].copy()
    total     = len(df)
    valid     = df[df["stress_level_value"] >= 0].copy()
    off_wrist = df[df["stress_level_value"] < 0]

    if valid.empty:
        return {
            "total_readings": total, "valid_readings": 0,
            "off_wrist_readings": len(off_wrist),
        }, pd.DataFrame()

    vals = valid["stress_level_value"]

    bucket_counts = {}
    for name, (lo, hi) in STRESS_BUCKETS.items():
        bucket_counts[f"pct_{name}"] = round(
            len(vals[(vals >= lo) & (vals <= hi)]) / len(vals) * 100, 1
        )

    valid = valid.sort_values("stress_level_time").reset_index(drop=True)
    valid["low_stress"] = valid["stress_level_value"] <= 25
    valid["group"]      = (valid["low_stress"] != valid["low_stress"].shift()).cumsum()
    deep_rest_windows   = []
    for _, g in valid[valid["low_stress"]].groupby("group"):
        if len(g) >= 3:
            deep_rest_windows.append({
                "start": pd.Timestamp(g["stress_level_time"].iloc[0]).isoformat(),
                "end":   pd.Timestamp(g["stress_level_time"].iloc[-1]).isoformat(),
                "duration_minutes": round(
                    (g["stress_level_time"].iloc[-1] -
                     g["stress_level_time"].iloc[0]).total_seconds() / 60, 1
                ),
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
        columns={"stress_level_time": "timestamp", "stress_level_value": "stress_score"}
    )
    return summary, stress_df


def extract_hr_summary(hr_df: pd.DataFrame) -> dict:
    if hr_df.empty:
        return {}
    bpm = hr_df["heart_rate_bpm"]
    return {
        "total_readings":   int(len(bpm)),
        "mean_bpm":         round(float(bpm.mean()), 1),
        "min_bpm":          int(bpm.min()),
        "max_bpm":          int(bpm.max()),
        "std_bpm":          round(float(bpm.std()), 1),
        "pct_below_60_bpm": round(float((bpm < 60).sum() / len(bpm) * 100), 1),
        "pct_60_80_bpm":    round(float(((bpm >= 60) & (bpm <= 80)).sum() / len(bpm) * 100), 1),
        "pct_above_80_bpm": round(float((bpm > 80).sum() / len(bpm) * 100), 1),
    }


def extract_events(sheets: dict) -> dict:
    if "event_mesgs" not in sheets:
        return {}

    ev = sheets["event_mesgs"].copy().sort_values("timestamp")

    transitions = [
        {
            "timestamp":         pd.Timestamp(row["timestamp"]).isoformat(),
            "detected_activity": str(row.get("activity_type", "")),
            "event_type":        str(row.get("event_type", "")),
        }
        for _, row in ev.iterrows()
    ]

    sedentary_to_movement = sum(
        1 for t in transitions if t["detected_activity"] != "sedentary"
    )
    movement_durations = []
    ev_sorted = ev.reset_index(drop=True)
    for i in range(len(ev_sorted) - 1):
        row      = ev_sorted.iloc[i]
        next_row = ev_sorted.iloc[i + 1]
        if str(row.get("activity_type", "")) == "generic":
            movement_durations.append(
                (next_row["timestamp"] - row["timestamp"]).total_seconds()
            )

    return {
        "total_transitions":              len(transitions),
        "movement_episodes":              sedentary_to_movement,
        "mean_movement_duration_seconds": round(float(np.mean(movement_durations)), 1)
                                          if movement_durations else 0,
        "max_movement_duration_seconds":  int(max(movement_durations))
                                          if movement_durations else 0,
        "transitions":                    transitions,
    }


# ---------------------------------------------------------------------------
# Per-file insight rules
# ---------------------------------------------------------------------------

def derive_insights(data: dict) -> list[dict]:
    """
    Apply heuristic rules to produce human-readable insight messages.
    Each insight: {category, level (info/warn/alert), message}.
    """
    flags = []

    rhr       = data.get("resting_hr", {})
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

    hr_stats = data.get("heart_rate_stats", {})
    if hr_stats.get("max_bpm", 0) > 110:
        flags.append({"category": "heart_rate", "level": "warn",
                      "message": f"Peak HR of {hr_stats['max_bpm']} bpm during monitoring window — check for brief arousal events."})

    stress      = data.get("stress", {})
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

    off_wrist     = stress.get("off_wrist_readings", 0)
    total_stress  = stress.get("total_readings", 1)
    off_wrist_pct = off_wrist / total_stress * 100 if total_stress else 0
    if off_wrist_pct > 20:
        flags.append({"category": "data_quality", "level": "warn",
                      "message": f"{off_wrist_pct:.0f}% of stress readings are off-wrist — consider tightening the watch band for overnight wear."})

    steps = data.get("activity", {}).get("total_steps", 0)
    if steps > 0:
        flags.append({"category": "activity", "level": "info",
                      "message": f"{steps} steps recorded during monitoring window (early morning or pre-sleep movement)."})

    rmr = data.get("calibration", {}).get("resting_metabolic_rate_kcal")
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
# Period / aggregate analysis
# ---------------------------------------------------------------------------

def _trend_direction(slope: float | None, threshold: float) -> str:
    if slope is None:
        return "stable"
    if slope > threshold:
        return "rising"
    if slope < -threshold:
        return "falling"
    return "stable"


def _ols_slope(series: pd.Series) -> float | None:
    """Ordinary-least-squares slope (units per day-index)."""
    s = pd.to_numeric(series, errors="coerce").dropna()
    if len(s) < 2:
        return None
    x = np.arange(len(s), dtype=float)
    return round(float(np.polyfit(x, s.values, 1)[0]), 3)


def compute_period_analysis(rows: list[dict]) -> dict:
    """
    Compute multi-day trend and period-level summary from the aggregate rows list.

    Metrics produced:
      - Period date range and day count
      - Period totals  (steps)
      - Period averages (RHR, mean HR, mean stress, deep rest windows/night)
      - Linear-regression slope for RHR, stress, and steps (units per day-index)
      - Trend direction labels (rising / stable / falling) with per-metric thresholds
      - Recovery score per day (composite: lower stress + more deep-rest = higher score)
      - Best / worst recovery day and most active day
      - Watch wear rate across the period
      - Period-level insight messages
    """
    if not rows:
        return {}

    df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    n  = len(df)

    # ── Slopes ────────────────────────────────────────────────────────────────
    rhr_slope    = _ols_slope(df["final_resting_hr_bpm"])
    stress_slope = _ols_slope(df["stress_mean"])
    steps_slope  = _ols_slope(df["total_steps"])
    hr_slope     = _ols_slope(df["hr_mean_bpm"])

    # ── Averages ──────────────────────────────────────────────────────────────
    def _avg(col: str) -> float | None:
        s = pd.to_numeric(df[col], errors="coerce")
        return round(float(s.mean()), 1) if s.notna().any() else None

    avg_rhr    = _avg("final_resting_hr_bpm")
    avg_hr     = _avg("hr_mean_bpm")
    avg_stress = _avg("stress_mean")

    # ── Deep rest ─────────────────────────────────────────────────────────────
    deep_rest_col   = pd.to_numeric(df["deep_rest_windows"], errors="coerce").fillna(0)
    pct_with_rest   = round((deep_rest_col > 0).sum() / n * 100, 1)
    mean_deep_rest  = round(float(deep_rest_col.mean()), 1)

    # ── Data quality (watch wear rate) ────────────────────────────────────────
    valid_sum    = pd.to_numeric(df.get("stress_valid_readings",       pd.Series(dtype=float)), errors="coerce").fillna(0).sum()
    offwrist_sum = pd.to_numeric(df.get("stress_off_wrist_readings",   pd.Series(dtype=float)), errors="coerce").fillna(0).sum()
    total_readings = valid_sum + offwrist_sum
    wear_pct     = round(valid_sum / total_readings * 100, 1) if total_readings > 0 else None

    # ── Recovery score (composite, higher = better recovery) ─────────────────
    # Formula: (100 - mean_stress) + (deep_rest_windows × 10)
    # Rationale: stress contributes 0–100 pts (inverted), each deep-rest window
    # adds 10 pts as a bonus for sustained low-stress periods.
    stress_num = pd.to_numeric(df["stress_mean"], errors="coerce").fillna(50)
    df["_recovery_score"] = (100 - stress_num) + deep_rest_col * 10

    best_day        = df.loc[df["_recovery_score"].idxmax(), "date"]
    worst_day       = df.loc[df["_recovery_score"].idxmin(), "date"]
    most_active_day = df.loc[pd.to_numeric(df["total_steps"], errors="coerce").fillna(0).idxmax(), "date"]

    # ── HR zone analysis across the period ────────────────────────────────────
    total_steps = int(pd.to_numeric(df["total_steps"], errors="coerce").fillna(0).sum())

    # ── Period-level insights ─────────────────────────────────────────────────
    insights = []

    if rhr_slope is not None:
        if rhr_slope > 0.3:
            insights.append({"level": "warn", "category": "rhr_trend",
                "message": f"Resting HR rising at +{rhr_slope:.2f} bpm/day over {n} days — watch for overtraining or cumulative fatigue."})
        elif rhr_slope < -0.3:
            insights.append({"level": "info", "category": "rhr_trend",
                "message": f"Resting HR falling at {rhr_slope:.2f} bpm/day — positive cardiovascular adaptation signal."})
        else:
            insights.append({"level": "info", "category": "rhr_trend",
                "message": f"Resting HR is stable across the {n}-day period (slope {rhr_slope:+.2f} bpm/day)."})

    if stress_slope is not None:
        if stress_slope > 0.5:
            insights.append({"level": "alert", "category": "stress_trend",
                "message": f"Stress trending upward at +{stress_slope:.2f} units/day over {n} days — consider recovery interventions."})
        elif stress_slope < -0.5:
            insights.append({"level": "info", "category": "stress_trend",
                "message": f"Stress trending downward at {stress_slope:.2f} units/day — recovery quality improving across the period."})
        else:
            insights.append({"level": "info", "category": "stress_trend",
                "message": f"Stress levels stable across the period (slope {stress_slope:+.2f}/day)."})

    if pct_with_rest < 50:
        insights.append({"level": "warn", "category": "sleep_quality",
            "message": f"Deep rest detected on only {pct_with_rest:.0f}% of nights — sleep quality may be consistently disrupted."})
    elif pct_with_rest == 100:
        insights.append({"level": "info", "category": "sleep_quality",
            "message": "Deep rest windows present on every night in the period — consistently good recovery quality."})
    else:
        insights.append({"level": "info", "category": "sleep_quality",
            "message": f"Deep rest detected on {pct_with_rest:.0f}% of nights — generally good sleep across the period."})

    if wear_pct is not None and wear_pct < 80:
        insights.append({"level": "warn", "category": "data_quality",
            "message": f"Watch worn for {wear_pct:.0f}% of stress readings — tighten the band for more complete overnight data."})

    if steps_slope is not None and steps_slope > 50:
        insights.append({"level": "info", "category": "activity_trend",
            "message": f"Activity (steps) trending upward at +{steps_slope:.0f} steps/day — positive engagement."})
    elif steps_slope is not None and steps_slope < -50:
        insights.append({"level": "warn", "category": "activity_trend",
            "message": f"Activity (steps) declining at {steps_slope:.0f} steps/day — check for increased sedentary behaviour."})

    if avg_stress is not None and avg_rhr is not None:
        if avg_stress > 50 and avg_rhr > 70:
            insights.append({"level": "warn", "category": "combined",
                "message": f"Both average stress ({avg_stress}) and resting HR ({avg_rhr} bpm) are elevated across the period — this combination may indicate under-recovery."})

    return {
        "period_start":               df["date"].iloc[0],
        "period_end":                 df["date"].iloc[-1],
        "n_days":                     n,
        "total_steps":                total_steps,
        "avg_resting_hr_bpm":         avg_rhr,
        "avg_mean_hr_bpm":            avg_hr,
        "avg_mean_stress":            avg_stress,
        "mean_deep_rest_per_night":   mean_deep_rest,
        "pct_nights_with_deep_rest":  pct_with_rest,
        "overall_wear_pct":           wear_pct,
        "rhr_slope_bpm_per_day":      rhr_slope,
        "rhr_trend":                  _trend_direction(rhr_slope, 0.3),
        "stress_slope_per_day":       stress_slope,
        "stress_trend":               _trend_direction(stress_slope, 0.5),
        "steps_slope_per_day":        round(steps_slope) if steps_slope is not None else None,
        "steps_trend":                _trend_direction(steps_slope, 50),
        "hr_slope_per_day":           hr_slope,
        "best_recovery_day":          best_day,
        "worst_recovery_day":         worst_day,
        "most_active_day":            most_active_day,
        "period_insights":            insights,
        "_df":                        df,   # retained for sparkline generation only
    }


# ---------------------------------------------------------------------------
# HTML helpers
# ---------------------------------------------------------------------------

_HTML_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
       background: #f5f7fa; color: #1a1a2e; font-size: 14px; }
.page { max-width: 980px; margin: 0 auto; padding: 24px 16px; }
h1 { font-size: 22px; font-weight: 700; color: #0f3460; margin-bottom: 4px; }
h2 { font-size: 15px; font-weight: 600; color: #16213e; margin: 20px 0 10px; }
h3 { font-size: 13px; font-weight: 600; color: #334155; margin: 12px 0 6px; }
.subtitle { color: #666; font-size: 12px; margin-bottom: 20px; }
.card { background: #fff; border-radius: 10px; padding: 16px;
        box-shadow: 0 1px 4px rgba(0,0,0,.08); margin-bottom: 16px; }
.metrics-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px,1fr)); gap: 12px; margin-bottom:16px; }
.metric-card { background: #fff; border-radius: 10px; padding: 14px 16px;
               box-shadow: 0 1px 4px rgba(0,0,0,.08); text-align: center; }
.metric-value { font-size: 26px; font-weight: 700; color: #0f3460; }
.metric-label { font-size: 11px; color: #888; margin-top: 4px; text-transform: uppercase; letter-spacing: .5px; }
.metric-sub   { font-size: 11px; color: #94a3b8; margin-top: 2px; }
.insight { display: flex; align-items: flex-start; gap: 10px; padding: 10px 14px;
           border-radius: 8px; margin-bottom: 8px; }
.insight.info  { background: #eef6ff; border-left: 4px solid #3b82f6; }
.insight.warn  { background: #fffbeb; border-left: 4px solid #f59e0b; }
.insight.alert { background: #fef2f2; border-left: 4px solid #ef4444; }
.insight-badge { font-size: 10px; font-weight: 700; text-transform: uppercase;
                 padding: 2px 6px; border-radius: 4px; white-space: nowrap; margin-top: 2px; }
.badge-info  { background: #bfdbfe; color: #1d4ed8; }
.badge-warn  { background: #fde68a; color: #92400e; }
.badge-alert { background: #fecaca; color: #991b1b; }
.insight-cat { font-size: 10px; color: #aaa; margin-bottom: 2px; text-transform: uppercase; }
.insight-msg { font-size: 13px; line-height: 1.4; flex: 1; }
.bar-wrap { margin: 6px 0; }
.bar-label { display: flex; justify-content: space-between; font-size: 12px;
             color: #555; margin-bottom: 2px; }
.bar-track { background: #e5e7eb; border-radius: 4px; height: 10px; overflow: hidden; }
.bar-fill  { height: 100%; border-radius: 4px; }
.resting-bar { background: #34d399; }
.low-bar     { background: #60a5fa; }
.medium-bar  { background: #f59e0b; }
.high-bar    { background: #ef4444; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { background: #f1f5f9; text-align: left; padding: 8px 10px; font-weight: 600;
     color: #475569; border-bottom: 2px solid #e2e8f0; }
td { padding: 7px 10px; border-bottom: 1px solid #f1f5f9; }
tr:last-child td { border-bottom: none; }
tr:hover td { background: #f8fafc; }
.two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.three-col { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
@media (max-width: 640px) { .two-col, .three-col { grid-template-columns: 1fr; } }
.footer { text-align: center; font-size: 11px; color: #bbb; margin-top: 24px; }
.trend-pill { display:inline-block; font-size:11px; font-weight:600; padding:2px 8px;
              border-radius:20px; margin-left:6px; }
.trend-rising  { background:#fee2e2; color:#b91c1c; }
.trend-falling { background:#dcfce7; color:#166534; }
.trend-stable  { background:#f1f5f9; color:#475569; }
.highlight-card { border-radius:10px; padding:14px 16px; text-align:center;
                  box-shadow: 0 1px 4px rgba(0,0,0,.08); }
.highlight-best  { background: #f0fdf4; border: 1px solid #86efac; }
.highlight-worst { background: #fff7ed; border: 1px solid #fdba74; }
.highlight-active { background: #eff6ff; border: 1px solid #93c5fd; }
.highlight-date  { font-size:18px; font-weight:700; color:#0f3460; }
.highlight-label { font-size:11px; color:#888; margin-top:4px; text-transform:uppercase; }
.sparkline-wrap  { margin-top:8px; }
.sparkline-title { font-size:11px; color:#94a3b8; margin-bottom:4px; text-transform:uppercase; letter-spacing:.5px; }
.sparkline       { display:flex; align-items:flex-end; gap:3px; height:56px; padding:0 2px; }
.sparkline-bar   { flex:1; border-radius:2px 2px 0 0; min-height:3px; cursor:default; }
.spark-dates     { display:flex; justify-content:space-between; font-size:9px; color:#cbd5e1; margin-top:2px; }
hr.section { border:none; border-top:1px solid #e2e8f0; margin: 20px 0; }
"""


def _fmt(val, decimals=1, suffix="") -> str:
    if val is None:
        return "—"
    try:
        return f"{round(float(val), decimals)}{suffix}"
    except (TypeError, ValueError):
        return str(val)


def _trend_pill(direction: str) -> str:
    arrows = {"rising": "▲ rising", "falling": "▼ falling", "stable": "● stable"}
    return f'<span class="trend-pill trend-{direction}">{arrows.get(direction, direction)}</span>'


def _pct_bar(label: str, pct: float | None, css_class: str) -> str:
    p = pct or 0
    return f"""<div class="bar-wrap">
      <div class="bar-label"><span>{label}</span><span>{_fmt(pct, 1, '%')}</span></div>
      <div class="bar-track"><div class="bar-fill {css_class}" style="width:{min(p,100):.1f}%"></div></div>
    </div>"""


def _sparkline(values: list, dates: list, color: str, low_is_good: bool = False) -> str:
    """Generate a CSS flex-bar sparkline. Tooltip shows date + value on hover."""
    clean = [(d, v) for d, v in zip(dates, values) if v is not None and not (isinstance(v, float) and np.isnan(v))]
    if not clean:
        return "<span style='color:#ddd;font-size:11px'>no data</span>"
    vals  = [v for _, v in clean]
    vmin, vmax = min(vals), max(vals)
    rng   = vmax - vmin if vmax != vmin else 1

    bars = ""
    for date, val in clean:
        norm = (val - vmin) / rng          # 0 = lowest, 1 = highest
        if low_is_good:
            norm = 1 - norm               # invert so lower value = taller bar
        px   = max(4, int(norm * 48) + 4)  # 4–52 px range
        bars += (
            f'<div class="sparkline-bar" style="height:{px}px;background:{color}"'
            f' title="{date}: {val:.1f}"></div>'
        )

    first, last = clean[0][0], clean[-1][0]
    return (
        f'<div class="sparkline">{bars}</div>'
        f'<div class="spark-dates"><span>{first}</span><span>{last}</span></div>'
    )


def _insight_cards(flags: list[dict]) -> str:
    if not flags:
        return "<p style='color:#888;font-size:13px'>No insights generated.</p>"
    html = ""
    for f in flags:
        lvl = f["level"]
        html += (
            f'<div class="insight {lvl}">'
            f'<div class="insight-msg">'
            f'<div class="insight-cat">{f["category"]}</div>'
            f'{f["message"]}'
            f'</div>'
            f'<span class="insight-badge badge-{lvl}">{lvl}</span>'
            f'</div>'
        )
    return html


# ---------------------------------------------------------------------------
# Per-file HTML report
# ---------------------------------------------------------------------------

def build_report_html(insights: dict, filename: str) -> str:
    meta      = insights.get("metadata", {})
    cal       = insights.get("calibration", {})
    rhr       = insights.get("resting_hr", {})
    hr_stats  = insights.get("heart_rate_stats", {})
    activity  = insights.get("activity", {})
    stress    = insights.get("stress", {})
    events    = insights.get("events", {})
    flags     = insights.get("insights", [])
    processed = insights.get("processed_at_utc", "")[:19].replace("T", " ")
    date_str  = (activity.get("monitoring_window_start") or "")[:10] or "Unknown date"
    device    = meta.get("device", "Unknown device")

    kv = [
        (_fmt(rhr.get("final_resting_hr_bpm")),              "Resting HR (bpm)"),
        (_fmt(hr_stats.get("mean_bpm")),                      "Mean HR (bpm)"),
        (_fmt(stress.get("mean_stress")),                     "Mean Stress"),
        (_fmt(activity.get("total_steps"), 0),                "Steps"),
        (_fmt(cal.get("resting_metabolic_rate_kcal"), 0),     "RMR (kcal/day)"),
        (_fmt(activity.get("total_distance_m"), 0),           "Distance (m)"),
        (_fmt(activity.get("monitoring_duration_minutes"), 1),"Duration (min)"),
        (_fmt(stress.get("deep_rest_window_count"), 0),       "Deep Rest Windows"),
    ]
    metrics_html = "".join(
        f'<div class="metric-card"><div class="metric-value">{v}</div>'
        f'<div class="metric-label">{l}</div></div>'
        for v, l in kv
    )

    bd = stress.get("bucket_distribution", {})
    stress_bars = (
        _pct_bar("Resting (0–25)", bd.get("pct_resting"), "resting-bar") +
        _pct_bar("Low (26–50)",    bd.get("pct_low"),     "low-bar") +
        _pct_bar("Medium (51–75)", bd.get("pct_medium"),  "medium-bar") +
        _pct_bar("High (76–100)",  bd.get("pct_high"),    "high-bar")
    )
    hr_bars = (
        _pct_bar("Below 60 bpm", hr_stats.get("pct_below_60_bpm"), "resting-bar") +
        _pct_bar("60–80 bpm",    hr_stats.get("pct_60_80_bpm"),    "low-bar") +
        _pct_bar("Above 80 bpm", hr_stats.get("pct_above_80_bpm"), "medium-bar")
    )

    dw = stress.get("deep_rest_windows", [])
    if dw:
        deep_rest_rows = "".join(
            f"<tr><td>{w['start'][11:16]}</td><td>{w['end'][11:16]}</td>"
            f"<td>{w['duration_minutes']} min</td><td>{w['mean_stress']}</td></tr>"
            for w in dw
        )
        deep_rest_html = (
            "<table><tr><th>Start</th><th>End</th><th>Duration</th><th>Mean Stress</th></tr>"
            + deep_rest_rows + "</table>"
        )
    else:
        deep_rest_html = "<p style='color:#888;font-size:13px'>No sustained low-stress windows detected.</p>"

    by_type  = activity.get("by_activity_type", {})
    act_rows = "".join(
        f"<tr><td>{act}</td><td>{v['interval_count']}</td>"
        f"<td>{v['total_steps']}</td><td>{v['total_distance_m']:.0f} m</td>"
        f"<td>{v['total_active_time_s']} s</td><td>{v['total_calories_kcal']} kcal</td></tr>"
        for act, v in by_type.items()
    ) if by_type else "<tr><td colspan='6' style='color:#888'>No activity data.</td></tr>"

    alert_count = sum(1 for f in flags if f["level"] == "alert")
    warn_count  = sum(1 for f in flags if f["level"] == "warn")
    badge_row   = (
        (f'<span class="insight-badge badge-alert">{alert_count} alert{"s" if alert_count>1 else ""}</span> ' if alert_count else "") +
        (f'<span class="insight-badge badge-warn">{warn_count} warning{"s" if warn_count>1 else ""}</span>'  if warn_count  else "")
    )

    rhr_snaps = rhr.get("snapshots", [])
    rhr_table = (
        "<table><tr><th>Time</th><th>Resting HR</th><th>Current Day RHR</th></tr>"
        + "".join(
            f"<tr><td>{s['timestamp'][11:19]}</td>"
            f"<td>{s['resting_heart_rate_bpm']} bpm</td>"
            f"<td>{s['current_day_resting_hr_bpm']} bpm</td></tr>"
            for s in rhr_snaps
        )
        + "</table>"
    ) if rhr_snaps else "<p style='color:#888;font-size:13px'>No RHR data.</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Wellness Report – {date_str}</title>
  <style>{_HTML_CSS}</style>
</head>
<body><div class="page">
  <h1>Garmin Wellness Report</h1>
  <p class="subtitle">{filename} &nbsp;|&nbsp; {date_str} &nbsp;|&nbsp; {device} &nbsp;|&nbsp; Processed {processed} UTC</p>

  <h2>Key Metrics</h2>
  <div class="metrics-grid">{metrics_html}</div>

  <h2>Insights {badge_row}</h2>
  <div class="card">{_insight_cards(flags)}</div>

  <div class="two-col">
    <div>
      <h2>Heart Rate</h2>
      <div class="card">
        <table>
          <tr><th>Metric</th><th>Value</th></tr>
          <tr><td>Total readings</td><td>{_fmt(hr_stats.get('total_readings'), 0)}</td></tr>
          <tr><td>Mean</td><td>{_fmt(hr_stats.get('mean_bpm'))} bpm</td></tr>
          <tr><td>Min / Max</td><td>{_fmt(hr_stats.get('min_bpm'),0)} / {_fmt(hr_stats.get('max_bpm'),0)} bpm</td></tr>
          <tr><td>Std dev</td><td>{_fmt(hr_stats.get('std_bpm'))} bpm</td></tr>
        </table>
        <br>{hr_bars}
      </div>
    </div>
    <div>
      <h2>Stress</h2>
      <div class="card">
        <table>
          <tr><th>Metric</th><th>Value</th></tr>
          <tr><td>Valid / Total</td><td>{_fmt(stress.get('valid_readings'),0)} / {_fmt(stress.get('total_readings'),0)}</td></tr>
          <tr><td>Off-wrist</td><td>{_fmt(stress.get('off_wrist_readings'),0)}</td></tr>
          <tr><td>Mean / Std dev</td><td>{_fmt(stress.get('mean_stress'))} / {_fmt(stress.get('std_stress'))}</td></tr>
          <tr><td>Min / Max</td><td>{_fmt(stress.get('min_stress'),0)} / {_fmt(stress.get('max_stress'),0)}</td></tr>
        </table>
        <br>{stress_bars}
      </div>
    </div>
  </div>

  <h2>Deep Rest / Recovery Windows</h2>
  <div class="card">{deep_rest_html}</div>

  <h2>Activity Summary</h2>
  <div class="card">
    <table>
      <tr><th>Activity Type</th><th>Intervals</th><th>Steps</th><th>Distance</th><th>Active Time</th><th>Calories</th></tr>
      {act_rows}
    </table>
  </div>

  <div class="two-col">
    <div>
      <h2>Resting HR Snapshots</h2>
      <div class="card">{rhr_table}</div>
    </div>
    <div>
      <h2>Device &amp; File Info</h2>
      <div class="card">
        <table>
          <tr><th>Field</th><th>Value</th></tr>
          <tr><td>Device</td><td>{meta.get('device','—')}</td></tr>
          <tr><td>Manufacturer</td><td>{meta.get('manufacturer','—')}</td></tr>
          <tr><td>Serial</td><td>{meta.get('serial_number','—')}</td></tr>
          <tr><td>SW Version</td><td>{meta.get('software_version','—')}</td></tr>
          <tr><td>RMR</td><td>{_fmt(cal.get('resting_metabolic_rate_kcal'),0)} kcal/day</td></tr>
          <tr><td>Movement episodes</td><td>{_fmt(events.get('movement_episodes'),0)}</td></tr>
        </table>
      </div>
    </div>
  </div>

  <p class="footer">Generated by garmin_fit_analyser.py &nbsp;|&nbsp; {processed} UTC</p>
</div></body></html>"""


# ---------------------------------------------------------------------------
# Aggregate / period HTML report
# ---------------------------------------------------------------------------

def build_aggregate_html(agg_df: pd.DataFrame, period: dict) -> str:
    n        = period.get("n_days", len(agg_df))
    p_start  = period.get("period_start", "")
    p_end    = period.get("period_end", "")
    df       = period.get("_df", agg_df)

    # ── Period overview metrics ──────────────────────────────────────────────
    rhr_dir    = period.get("rhr_trend", "stable")
    stress_dir = period.get("stress_trend", "stable")
    steps_dir  = period.get("steps_trend", "stable")

    overview_kv = [
        (_fmt(period.get("avg_resting_hr_bpm")),         "Avg Resting HR",  _trend_pill(rhr_dir)),
        (_fmt(period.get("avg_mean_stress")),             "Avg Stress",      _trend_pill(stress_dir)),
        (_fmt(period.get("avg_mean_hr_bpm")),             "Avg Mean HR",     ""),
        (_fmt(period.get("total_steps"), 0),              "Total Steps",     _trend_pill(steps_dir)),
        (_fmt(period.get("pct_nights_with_deep_rest"),0,"%"), "Nights w/ Deep Rest", ""),
        (_fmt(period.get("mean_deep_rest_per_night")),    "Avg Deep Rest Windows/Night", ""),
        (_fmt(period.get("overall_wear_pct"), 0, "%"),    "Watch Wear Rate", ""),
        (str(n),                                          "Days",            ""),
    ]
    overview_cards = "".join(
        f'<div class="metric-card">'
        f'<div class="metric-value">{v}</div>'
        f'<div class="metric-label">{l}</div>'
        f'<div class="metric-sub">{sub}</div>'
        f'</div>'
        for v, l, sub in overview_kv
    )

    # ── Best / worst / most active day highlights ───────────────────────────
    highlights = f"""
    <div class="three-col">
      <div class="highlight-card highlight-best">
        <div class="highlight-date">{period.get('best_recovery_day','—')}</div>
        <div class="highlight-label">Best Recovery Day</div>
      </div>
      <div class="highlight-card highlight-worst">
        <div class="highlight-date">{period.get('worst_recovery_day','—')}</div>
        <div class="highlight-label">Worst Recovery Day</div>
      </div>
      <div class="highlight-card highlight-active">
        <div class="highlight-date">{period.get('most_active_day','—')}</div>
        <div class="highlight-label">Most Active Day</div>
      </div>
    </div>"""

    # ── Trend slope table ────────────────────────────────────────────────────
    slopes = [
        ("Resting HR",  period.get("rhr_slope_bpm_per_day"),    "bpm/day",  rhr_dir),
        ("Mean Stress", period.get("stress_slope_per_day"),      "units/day", stress_dir),
        ("Steps",       period.get("steps_slope_per_day"),       "steps/day", steps_dir),
        ("Mean HR",     period.get("hr_slope_per_day"),          "bpm/day",  _trend_direction(period.get("hr_slope_per_day"), 0.3)),
    ]
    slope_rows = "".join(
        f"<tr><td>{m}</td><td>{_fmt(s, 2)}</td><td>{u}</td><td>{_trend_pill(d)}</td></tr>"
        for m, s, u, d in slopes
    )
    slope_table = (
        "<table><tr><th>Metric</th><th>Slope</th><th>Unit</th><th>Direction</th></tr>"
        + slope_rows + "</table>"
    )

    # ── Sparklines ──────────────────────────────────────────────────────────
    dates      = list(df["date"])
    rhr_vals   = list(pd.to_numeric(df["final_resting_hr_bpm"], errors="coerce"))
    stress_vals = list(pd.to_numeric(df["stress_mean"],          errors="coerce"))
    steps_vals  = list(pd.to_numeric(df["total_steps"],          errors="coerce"))
    dr_vals     = list(pd.to_numeric(df["deep_rest_windows"],    errors="coerce"))

    spark_rhr    = _sparkline(rhr_vals,    dates, "#ef4444", low_is_good=True)
    spark_stress = _sparkline(stress_vals, dates, "#f59e0b", low_is_good=True)
    spark_steps  = _sparkline(steps_vals,  dates, "#3b82f6", low_is_good=False)
    spark_dr     = _sparkline(dr_vals,     dates, "#34d399", low_is_good=False)

    sparklines_html = f"""
    <div class="two-col">
      <div class="card">
        <h3>Resting HR (bpm) — lower is better</h3>
        <div class="sparkline-wrap">{spark_rhr}</div>
        <p style="font-size:11px;color:#94a3b8;margin-top:6px">
          Slope: {_fmt(period.get('rhr_slope_bpm_per_day'),3)} bpm/day &nbsp;·&nbsp; Avg: {_fmt(period.get('avg_resting_hr_bpm'))} bpm
        </p>
      </div>
      <div class="card">
        <h3>Mean Stress — lower is better</h3>
        <div class="sparkline-wrap">{spark_stress}</div>
        <p style="font-size:11px;color:#94a3b8;margin-top:6px">
          Slope: {_fmt(period.get('stress_slope_per_day'),3)}/day &nbsp;·&nbsp; Avg: {_fmt(period.get('avg_mean_stress'))}
        </p>
      </div>
      <div class="card">
        <h3>Daily Steps</h3>
        <div class="sparkline-wrap">{spark_steps}</div>
        <p style="font-size:11px;color:#94a3b8;margin-top:6px">
          Slope: {_fmt(period.get('steps_slope_per_day'),0)} steps/day &nbsp;·&nbsp; Total: {_fmt(period.get('total_steps'),0)}
        </p>
      </div>
      <div class="card">
        <h3>Deep Rest Windows / Night</h3>
        <div class="sparkline-wrap">{spark_dr}</div>
        <p style="font-size:11px;color:#94a3b8;margin-top:6px">
          Avg: {_fmt(period.get('mean_deep_rest_per_night'))} &nbsp;·&nbsp; Nights with rest: {_fmt(period.get('pct_nights_with_deep_rest'),0)}%
        </p>
      </div>
    </div>"""

    # ── Daily detail table ───────────────────────────────────────────────────
    detail_cols = [
        ("date",                    "Date"),
        ("device",                  "Device"),
        ("total_steps",             "Steps"),
        ("final_resting_hr_bpm",    "RHR"),
        ("hr_mean_bpm",             "Mean HR"),
        ("stress_mean",             "Mean Stress"),
        ("stress_pct_resting",      "Stress% Rest"),
        ("deep_rest_windows",       "Deep Rest"),
        ("total_active_calories_kcal", "Active kcal"),
        ("resting_metabolic_rate_kcal","RMR kcal"),
        ("alert_count",             "Alerts"),
        ("warn_count",              "Warnings"),
    ]
    avail   = [(c, l) for c, l in detail_cols if c in agg_df.columns]
    t_head  = "".join(f"<th>{l}</th>" for _, l in avail)
    t_body  = ""
    for _, row in agg_df.iterrows():
        cells = ""
        for col, _ in avail:
            val = row.get(col)
            cell = "—" if pd.isna(val) else str(val)
            if col == "alert_count" and int(val or 0) > 0:
                cell = f'<span class="insight-badge badge-alert">{int(val)}</span>'
            elif col == "warn_count" and int(val or 0) > 0:
                cell = f'<span class="insight-badge badge-warn">{int(val)}</span>'
            cells += f"<td>{cell}</td>"
        t_body += f"<tr>{cells}</tr>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Wellness Period Report – {p_start} to {p_end}</title>
  <style>{_HTML_CSS}
  table {{ font-size: 12px; }}
  th, td {{ white-space: nowrap; }}
  </style>
</head>
<body><div class="page">
  <h1>Garmin Wellness — Period Report</h1>
  <p class="subtitle">{p_start} → {p_end} &nbsp;|&nbsp; {n} day{"s" if n!=1 else ""}</p>

  <h2>Period Overview</h2>
  <div class="metrics-grid">{overview_cards}</div>

  <h2>Period Insights</h2>
  <div class="card">{_insight_cards(period.get('period_insights', []))}</div>

  <h2>Notable Days</h2>
  {highlights}

  <h2>Trend Analysis</h2>
  <div class="two-col">
    <div class="card">{slope_table}</div>
    <div class="card">
      <p style="font-size:12px;color:#64748b;line-height:1.6">
        Slopes are calculated via ordinary least squares regression across all days
        in the period. <strong>Rising RHR or stress</strong> signals accumulating
        fatigue. <strong>Falling</strong> values indicate improving recovery or
        fitness. Thresholds: RHR ±0.3 bpm/day, Stress ±0.5/day, Steps ±50/day.
      </p>
    </div>
  </div>

  <h2>Daily Trends</h2>
  {sparklines_html}

  <h2>Daily Detail</h2>
  <div class="card" style="overflow-x:auto">
    <table><tr>{t_head}</tr>{t_body}</table>
  </div>

  <p class="footer">Generated by garmin_fit_analyser.py</p>
</div></body></html>"""


# ---------------------------------------------------------------------------
# Main file processor
# ---------------------------------------------------------------------------

def process_file(filepath: Path, output_dir: Path) -> dict | None:
    print(f"\n→ Processing: {filepath.name}")

    sheets = parse_fit_to_sheets(filepath)
    if not sheets:
        print("  ERROR: could not decode FIT file")
        return None

    if "monitoring_info_mesgs" not in sheets:
        print("  SKIP: missing monitoring_info_mesgs — not a wellness/monitoring file")
        return None

    local_ts = int(sheets["monitoring_info_mesgs"]["local_timestamp"].iloc[0])

    metadata       = extract_file_metadata(sheets)
    calibration    = extract_calibration(sheets)
    resting_hr     = extract_resting_hr(sheets)
    activity       = extract_activity_summary(sheets)
    stress_summary, stress_df = extract_stress_summary(sheets)
    hr_df          = extract_hr_timeline(sheets, local_ts)
    hr_stats       = extract_hr_summary(hr_df)
    events         = extract_events(sheets)

    insight_input = {
        "metadata": metadata, "calibration": calibration,
        "resting_hr": resting_hr, "heart_rate_stats": hr_stats,
        "activity": activity, "stress": stress_summary,
    }

    file_insights = {
        "source_file":      filepath.name,
        "processed_at_utc": datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat(),
        "metadata":         metadata,
        "calibration":      calibration,
        "resting_hr":       resting_hr,
        "heart_rate_stats": hr_stats,
        "activity":         activity,
        "stress":           stress_summary,
        "events":           events,
        "insights":         derive_insights(insight_input),
    }

    stem = filepath.stem
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / f"{stem}_insights.json"
    with open(json_path, "w") as f:
        json.dump(file_insights, f, indent=2, default=str)
    print(f"  ✓ Insights JSON  : {json_path.name}")

    html_path = output_dir / f"{stem}_report.html"
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_report_html(file_insights, filepath.name))
    print(f"  ✓ HTML report    : {html_path.name}")

    if not hr_df.empty:
        hr_path = output_dir / f"{stem}_hr_timeline.csv"
        hr_df.to_csv(hr_path, index=False)
        print(f"  ✓ HR timeline    : {hr_path.name} ({len(hr_df)} rows)")

    if not stress_df.empty:
        stress_path = output_dir / f"{stem}_stress_timeline.csv"
        stress_df.to_csv(stress_path, index=False)
        print(f"  ✓ Stress timeline: {stress_path.name} ({len(stress_df)} rows)")

    act = activity
    return {
        "file":                        filepath.name,
        "date":                        (act.get("monitoring_window_start") or "")[:10],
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
        "insight_levels":              ",".join(i["level"] for i in file_insights["insights"]),
        "alert_count":                 sum(1 for i in file_insights["insights"] if i["level"] == "alert"),
        "warn_count":                  sum(1 for i in file_insights["insights"] if i["level"] == "warn"),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Analyse Garmin wellness .fit files — produces HTML, JSON, and CSV reports")
    parser.add_argument("files", nargs="*", help="One or more .fit files to process")
    parser.add_argument("--dir",    type=str, default=None,             help="Directory to scan for .fit files")
    parser.add_argument("--output", type=str, default="wellness_output", help="Output directory (default: wellness_output)")
    args = parser.parse_args()

    file_paths: list[Path] = [Path(f) for f in args.files]
    if args.dir:
        file_paths += sorted(Path(args.dir).glob("*.fit"))

    if not file_paths:
        parser.print_help()
        sys.exit(1)

    output_dir = Path(args.output)
    print(f"Output directory : {output_dir.resolve()}")
    print(f"Files to process : {len(file_paths)}")

    aggregate_rows = []
    for fp in file_paths:
        if not fp.exists():
            print(f"  SKIP: {fp} not found")
            continue
        row = process_file(fp, output_dir)
        if row:
            aggregate_rows.append(row)

    if not aggregate_rows:
        print("\nNo files processed successfully.")
        sys.exit(1)

    agg_df = pd.DataFrame(aggregate_rows).sort_values("date")

    if len(aggregate_rows) > 1:
        agg_path = output_dir / "aggregate_wellness.csv"
        agg_df.to_csv(agg_path, index=False)
        print(f"\n✓ Aggregate CSV  : {agg_path} ({len(agg_df)} files)")

        period       = compute_period_analysis(aggregate_rows)
        html_agg     = output_dir / "aggregate_report.html"
        with open(html_agg, "w", encoding="utf-8") as f:
            f.write(build_aggregate_html(agg_df, period))
        print(f"✓ Period report  : {html_agg}")

        print("\n── Period summary ─────────────────────────────────────────")
        print(f"  Period          : {period['period_start']} → {period['period_end']} ({period['n_days']} days)")
        print(f"  Avg resting HR  : {_fmt(period['avg_resting_hr_bpm'])} bpm  ({period['rhr_trend']}, slope {_fmt(period['rhr_slope_bpm_per_day'],3)}/day)")
        print(f"  Avg stress      : {_fmt(period['avg_mean_stress'])}      ({period['stress_trend']}, slope {_fmt(period['stress_slope_per_day'],3)}/day)")
        print(f"  Total steps     : {period['total_steps']}")
        print(f"  Deep rest nights: {_fmt(period['pct_nights_with_deep_rest'],0)}%")
        print(f"  Best recovery   : {period['best_recovery_day']}")
        print(f"  Worst recovery  : {period['worst_recovery_day']}")
        print("\n── Period insights ────────────────────────────────────────")
        for ins in period.get("period_insights", []):
            icon = {"info": "ℹ", "warn": "⚠", "alert": "✗"}.get(ins["level"], "·")
            print(f"  {icon} [{ins['category']}] {ins['message']}")
    else:
        row = aggregate_rows[0]
        print("\n── Quick summary ──────────────────────────────────────────")
        for k, v in row.items():
            if v is not None and k not in ("insight_levels",):
                print(f"  {k:<40} {v}")

    print("\nDone.")


if __name__ == "__main__":
    main()
