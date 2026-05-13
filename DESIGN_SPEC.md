# Garmin Wellness FIT Analyser — Design Specification

## 1. Overview

`garmin_fit_analyser.py` reads one or more Garmin wellness `.fit` files, extracts health and activity metrics, applies heuristic insight rules, and produces four output types:

| Output | Scope | Purpose |
|--------|-------|---------|
| `<stem>_report.html` | Per file | Human-readable single-day wellness report |
| `<stem>_insights.json` | Per file | Machine-readable metrics for downstream use |
| `<stem>_hr_timeline.csv` | Per file | Time-series heart rate data |
| `<stem>_stress_timeline.csv` | Per file | Time-series stress data |
| `aggregate_wellness.csv` | All files | Flat table, one row per day |
| `aggregate_report.html` | All files | Period analysis with trends, sparklines, and insights |

---

## 2. Input

The tool accepts Garmin **monitoring/wellness FIT files** — typically named `*_WELLNESS.fit` and exported from a Garmin device.

### FIT File Parsing

Decoding uses `garmin-fit-sdk` (`Decoder` + `Stream`). The SDK returns a `messages` dict keyed by message type (e.g., `"monitoring_mesgs"`), where each value is a list of record dicts.

**Normalisation applied before conversion to DataFrames:**
- List-valued fields → comma-joined strings (e.g., `cycles_to_distance`)
- Timezone-aware datetimes → tz-stripped (pandas compatibility)

A file is skipped if `monitoring_info_mesgs` is absent — this message is the anchor for all timestamp reconstruction and is mandatory.

---

## 3. Processing Pipeline

```
.fit file
  └─► parse_fit_to_sheets()          – decode + normalise → dict[str, DataFrame]
        └─► extract_file_metadata()  – device identity
        └─► extract_calibration()    – RMR, cycles-to-distance/calorie factors
        └─► extract_resting_hr()     – resting HR snapshots
        └─► extract_hr_timeline()    – full HR time series (16-bit timestamp decode)
        └─► extract_hr_summary()     – HR statistics from timeline
        └─► extract_activity_summary() – steps, distance, calories by activity type
        └─► extract_stress_summary() – stress stats + deep-rest windows
        └─► extract_events()         – movement episode detection
        └─► derive_insights()        – per-file heuristic rules → insight messages
  └─► build_report_html()            – per-file HTML report
  └─► aggregate row                  – flat dict for CSV + period analysis

[Multiple files]
  └─► compute_period_analysis()      – OLS trends, averages, composite scores
  └─► build_aggregate_html()         – period HTML report with sparklines
```

---

## 4. Per-File Metrics

### 4.1 File Metadata (`file_id_mesgs`, `software_mesgs`)

| Field | Source column | Notes |
|-------|--------------|-------|
| `device` | `garmin_product` | Product name string |
| `manufacturer` | `manufacturer` | |
| `product_id` | `product` | Numeric product code |
| `serial_number` | `serial_number` | |
| `software_version` | `software_mesgs.version` | Firmware version; `null` if sheet absent |
| `file_type` | `type` | Should be `"monitoring"` |
| `file_created_utc` | `time_created` | ISO 8601 string |

---

### 4.2 Device Calibration (`monitoring_info_mesgs`)

| Field | Calculation |
|-------|------------|
| `resting_metabolic_rate_kcal` | Direct from `resting_metabolic_rate`; estimated daily energy burn at complete rest |
| `local_timestamp_raw` | Used as the base for HR timestamp reconstruction |
| `activity_calibration` | Zip of `activity_type`, `cycles_to_distance`, `cycles_to_calories`; provides per-activity conversion factors |

**`cycles_to_distance`** (metres per cycle) and **`cycles_to_calories`** (kcal per cycle) are comma-separated values in the FIT message, one entry per activity type listed in `activity_type`.

---

### 4.3 Resting Heart Rate (`monitoring_hr_data_mesgs`)

The device records periodic resting HR snapshots. Each row in the sheet yields one snapshot.

| Output field | Source | Meaning |
|--------------|--------|---------|
| `resting_heart_rate_bpm` | `resting_heart_rate` | Running device estimate of resting HR |
| `current_day_resting_hr_bpm` | `current_day_resting_heart_rate` | Today's tracked minimum HR so far |
| `final_resting_hr_bpm` | Last snapshot's `resting_heart_rate` | Value used in insight rules and aggregate CSV |
| `final_current_day_resting_hr_bpm` | Last snapshot's `current_day_resting_heart_rate` | |

---

### 4.4 Heart Rate Timeline (`monitoring_mesgs`)

Garmin HR samples use a **16-bit modular timestamp offset** (seconds) rather than a full 64-bit timestamp, to save space. The reconstruction algorithm:

```
1. Obtain local_timestamp from monitoring_info_mesgs (call it L).
2. base = L - (L mod 65536)          # align to 16-bit boundary
3. For each sample's timestamp_16 (ts16):
     if ts16 < previous_ts16:
         rollover_offset += 65536    # handle 16-bit counter wraparound
     full_local = base + ts16 + rollover_offset
     unix_epoch = full_local + 631065600   # Garmin epoch starts 1989-12-31
     utc_datetime = utcfromtimestamp(unix_epoch)
```

`631065600` is the offset in seconds between Unix epoch (1970-01-01) and Garmin epoch (1989-12-31 UTC).

Only rows where both `timestamp_16` and `heart_rate` are non-null are included.

**Output DataFrame columns:** `timestamp` (UTC datetime), `heart_rate_bpm` (float)

---

### 4.5 HR Summary Statistics

Computed from the HR timeline DataFrame.

| Metric | Formula |
|--------|---------|
| `total_readings` | `len(bpm)` |
| `mean_bpm` | `mean(bpm)` |
| `min_bpm` / `max_bpm` | `min` / `max` |
| `std_bpm` | `std(bpm)` — measures HR variability during the window |
| `pct_below_60_bpm` | `sum(bpm < 60) / n × 100` — fraction of readings in bradycardic/rest zone |
| `pct_60_80_bpm` | `sum(60 ≤ bpm ≤ 80) / n × 100` — normal resting range |
| `pct_above_80_bpm` | `sum(bpm > 80) / n × 100` — elevated zone |

---

### 4.6 Activity Summary (`monitoring_mesgs`)

Rows are filtered to those with non-null `activity_type` and `timestamp`. They are grouped by `activity_type`.

| Output field | Aggregation |
|-------------|------------|
| `interval_count` | Row count per group |
| `total_steps` | `sum(steps)` — cumulative step count in monitoring window |
| `total_distance_m` | `sum(distance)` — metres |
| `total_active_time_s` | `sum(active_time)` — seconds in active state |
| `total_calories_kcal` | `sum(active_calories)` — active calorie burn |

**Period totals** (`total_steps`, `total_distance_m`, `total_active_calories_kcal`) are the sums across all activity types.

`monitoring_window_start` / `monitoring_window_end` are the min/max timestamps in the filtered rows. `monitoring_duration_minutes` = `(end - start).total_seconds() / 60`.

> **Note:** These monitoring files typically capture overnight/sleep periods plus short windows before/after, not full-day step counts.

---

### 4.7 Stress Analysis (`stress_level_mesgs`)

Garmin encodes off-wrist as negative stress values. Readings are split:

- **Valid readings:** `stress_level_value >= 0`
- **Off-wrist readings:** `stress_level_value < 0`

**Summary statistics** (on valid readings only):

| Metric | Formula |
|--------|---------|
| `mean_stress` | `mean(valid values)` |
| `min_stress` / `max_stress` | Range |
| `std_stress` | Standard deviation |

**Bucket distribution** — percentage of valid readings in each zone:

| Zone | Range | Interpretation |
|------|-------|---------------|
| Resting | 0–25 | Deep rest / low physiological load |
| Low | 26–50 | Mild arousal, light activity |
| Medium | 51–75 | Moderate stress |
| High | 76–100 | High stress or intense activity |

Formula: `count(lo ≤ v ≤ hi) / total_valid × 100`

**Deep Rest Windows** — consecutive runs of at least 3 readings where `stress_level_value ≤ 25`. Each window records start time, end time, duration in minutes (`(last - first).total_seconds() / 60`), and mean stress. The threshold of ≥ 3 readings corresponds to approximately ≥ 6 minutes (readings are typically every 2 minutes).

---

### 4.8 Events (`event_mesgs`)

Events record auto-detected activity transitions.

| Metric | Calculation |
|--------|------------|
| `total_transitions` | Total event rows |
| `movement_episodes` | Count of transitions where `activity_type != "sedentary"` |
| `mean_movement_duration_seconds` | Mean duration of consecutive `generic` activity spans |
| `max_movement_duration_seconds` | Longest such span |

Movement duration is computed by pairing consecutive rows: if row i has `activity_type == "generic"`, the duration is `timestamp[i+1] - timestamp[i]` in seconds.

---

## 5. Per-File Insight Rules

Each rule produces `{category, level, message}`. Levels: `info` (blue), `warn` (yellow), `alert` (red).

### 5.1 Resting Heart Rate

| Condition | Level | Rationale |
|-----------|-------|-----------|
| `final_resting_hr_bpm > 80` | alert | Clinically elevated resting HR; can indicate stress, illness, dehydration, or overtraining |
| `final_resting_hr_bpm < 50` | info | Athletic bradycardia; generally benign but worth monitoring |
| Otherwise | info | Within normal adult range (50–80 bpm) |

### 5.2 Peak Heart Rate

| Condition | Level | Rationale |
|-----------|-------|-----------|
| `max_bpm > 110` during monitoring window | warn | Unexpected peak during sleep/rest; suggests arousal event, position change, or noise |

### 5.3 Mean Stress

| Condition | Level | Rationale |
|-----------|-------|-----------|
| `mean_stress > 60` | alert | Sustained high stress during rest = poor recovery signal |
| `mean_stress > 40` | warn | Moderate stress; partial disruption likely |
| Otherwise | info | Good rest quality |

### 5.4 Peak Stress

| Condition | Level |
|-----------|-------|
| `max_stress >= 75` | warn | Correlate with HR spike to identify specific arousal events |

### 5.5 Off-Wrist Rate

| Condition | Level |
|-----------|-------|
| `off_wrist_readings / total_readings > 20%` | warn | Insufficient overnight wear degrades data quality |

### 5.6 Recovery Windows

| Condition | Level |
|-----------|-------|
| `deep_rest_window_count == 0` | warn | No sustained rest periods detected |
| `deep_rest_window_count > 0` | info | At least one sustained low-stress window exists |

### 5.7 Activity & Metabolism

| Condition | Level |
|-----------|-------|
| `total_steps > 0` | info | Steps during monitoring window (pre/post-sleep movement) |
| `resting_metabolic_rate_kcal > 0` | info | Device-estimated daily metabolic baseline |

---

## 6. Period / Aggregate Analysis

Applies when ≥ 2 files are processed. Uses the flat aggregate row produced by each `process_file()` call.

### 6.1 Linear Regression (OLS Slope)

For each metric series, an ordinary least squares regression is fit against a zero-based day index:

```
x = [0, 1, 2, ..., n-1]   (day index, not calendar date gaps)
y = metric values for those days

slope, intercept = np.polyfit(x, y, 1)
```

The slope represents the **average change per day-index**. Day-index spacing is uniform regardless of actual date gaps.

Metrics regressed: `final_resting_hr_bpm`, `stress_mean`, `total_steps`, `hr_mean_bpm`.

**Trend direction thresholds:**

| Metric | Rising threshold | Falling threshold |
|--------|-----------------|------------------|
| Resting HR | > +0.3 bpm/day | < −0.3 bpm/day |
| Mean stress | > +0.5 /day | < −0.5 /day |
| Steps | > +50 /day | < −50 /day |
| Mean HR | > +0.3 bpm/day | < −0.3 bpm/day |

Values between the thresholds are classified as **stable**.

---

### 6.2 Period Averages

Simple arithmetic means across all days (NaN-safe):

- `avg_resting_hr_bpm` — mean of `final_resting_hr_bpm`
- `avg_mean_hr_bpm` — mean of `hr_mean_bpm`
- `avg_mean_stress` — mean of `stress_mean`
- `mean_deep_rest_per_night` — mean of `deep_rest_windows`
- `total_steps` — sum of `total_steps` across the period

---

### 6.3 Watch Wear Rate

```
wear_pct = stress_valid_readings_sum
           / (stress_valid_readings_sum + stress_off_wrist_readings_sum)
           × 100
```

Represents the fraction of stress sampling intervals during which the device was worn. A value below 80% suggests inconsistent overnight wear.

---

### 6.4 Recovery Score (Composite)

Used **only** to rank days for best/worst recovery identification. Not reported as a standalone metric.

```
recovery_score[day] = (100 − mean_stress[day]) + (deep_rest_windows[day] × 10)
```

| Component | Contribution | Rationale |
|-----------|-------------|-----------|
| `100 − mean_stress` | 0–100 pts | Lower stress = better recovery; inverted so higher score = better |
| `deep_rest_windows × 10` | 0–N×10 pts | Each sustained low-stress window is a bonus for prolonged parasympathetic activity |

Default stress fill for missing values: 50 (neutral midpoint).

**Best recovery day** = day with highest score.  
**Worst recovery day** = day with lowest score.  
**Most active day** = day with highest `total_steps`.

---

### 6.5 Period-Level Insight Rules

| Category | Condition | Level |
|----------|-----------|-------|
| `rhr_trend` | Slope > 0.3 bpm/day | warn — rising fatigue signal |
| `rhr_trend` | Slope < −0.3 bpm/day | info — cardiovascular adaptation |
| `rhr_trend` | Otherwise | info — stable |
| `stress_trend` | Slope > 0.5/day | alert — escalating physiological load |
| `stress_trend` | Slope < −0.5/day | info — improving recovery quality |
| `stress_trend` | Otherwise | info — stable |
| `sleep_quality` | Deep rest on < 50% of nights | warn — consistently disrupted sleep |
| `sleep_quality` | Deep rest on 100% of nights | info — consistently good recovery |
| `sleep_quality` | Otherwise | info — generally good |
| `data_quality` | Wear rate < 80% | warn — incomplete overnight data |
| `activity_trend` | Steps slope > +50/day | info — positive activity trend |
| `activity_trend` | Steps slope < −50/day | warn — declining activity |
| `combined` | avg_stress > 50 AND avg_rhr > 70 | warn — compound under-recovery signal |

---

## 7. Sparklines

The aggregate HTML report contains four CSS flex-bar sparklines (no JavaScript required):

| Sparkline | Column | Orientation | Colour |
|-----------|--------|-------------|--------|
| Resting HR | `final_resting_hr_bpm` | Low-is-good (taller bar = lower value) | Red `#ef4444` |
| Mean Stress | `stress_mean` | Low-is-good | Amber `#f59e0b` |
| Daily Steps | `total_steps` | High-is-good (taller bar = higher value) | Blue `#3b82f6` |
| Deep Rest Windows | `deep_rest_windows` | High-is-good | Green `#34d399` |

Bar height formula (low-is-good):
```
norm = (value − min) / range        # 0 = lowest value
norm_inverted = 1 − norm            # 1 = lowest value → tallest bar
height_px = max(4, norm_inverted × 48 + 4)   # 4–52 px
```

Each bar carries a `title` attribute showing `"date: value"` on hover.

---

## 8. Output Formats

### 8.1 HTML Reports (self-contained)

All CSS is inlined. No external resources or JavaScript required. Reports are printable and can be opened in any browser.

**Per-file report sections:**  
Key metrics grid · Insights · Heart rate stats + distribution bars · Stress stats + distribution bars · Deep rest windows table · Activity by type · RHR snapshots · Device info

**Period report sections (≥2 files):**  
Period overview metrics · Period insights · Best / worst / most active day highlights · Trend slope table · Four sparklines · Daily detail table

### 8.2 JSON (`_insights.json`)

Full nested structure. Suitable for further processing or feeding into an LLM for narrative generation. Uses `default=str` serialiser so all datetime types round-trip safely.

### 8.3 CSV files

`aggregate_wellness.csv` — one row per file, all key metrics as flat columns. Suitable for import into Excel, Tableau, or pandas for further analysis.

`_hr_timeline.csv` — columns: `timestamp` (ISO 8601 UTC), `heart_rate_bpm`.

`_stress_timeline.csv` — columns: `timestamp`, `stress_score`.

---

## 9. Threshold Reference

| Metric | Normal | Elevated / Concern | Threshold source |
|--------|--------|--------------------|-----------------|
| Resting HR | 50–80 bpm | > 80 bpm | General clinical guideline |
| Resting HR (athlete) | < 50 bpm | — | Recognised variant |
| Peak HR (monitoring window) | < 110 bpm | ≥ 110 bpm | Pragmatic: high during rest = arousal |
| Mean stress (single night) | ≤ 40 | > 60 alert, 41–60 warn | Garmin stress scale 0–100 |
| Peak stress | < 75 | ≥ 75 | Garmin high-stress zone |
| Off-wrist rate | < 20% | ≥ 20% | Data quality threshold |
| Deep rest streak | ≥ 3 readings (~6 min) | < 3 | Sustained parasympathetic activity |
| OLS RHR slope | ±0.3 bpm/day | — | Conservative: detects ~2 bpm shift over a week |
| OLS stress slope | ±0.5/day | — | Detects ~3.5 unit shift over a week |
| OLS steps slope | ±50 steps/day | — | Detects ~350 step shift over a week |
| Watch wear rate | ≥ 80% | < 80% | Practical data completeness |
