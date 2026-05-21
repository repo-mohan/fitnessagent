# Garmin FIT Files — Data Model (v2, Full Binary Decode)

> **Source files:** `WELLNESS.fit` · `METRICS.fit` · `SLEEP_DATA.fit`  
> **Device:** Garmin product 2772, serial 3339272482, firmware 5.0  
> **Session period:** 2022-12-31 23:00 UTC → 2023-01-01 00:45 UTC (~1h 45m)  
> **Protocol:** ANT+ FIT Protocol, profile 2049/2088, little-endian  
> **Decode method:** Raw binary parsing against FIT SDK global message catalogue + proprietary field inference

---

## 1. Decode Confidence Legend

| Symbol | Meaning |
|---|---|
| ✅ | Confirmed — field number and semantics match open FIT SDK specification |
| ⚠️ | Partially decoded — timestamp/structure confirmed; value semantics inferred from data patterns |
| ❌ | Proprietary / undecoded — global message number not in open FIT SDK; field purpose unknown |

---

## 2. Entity Catalogue

### 2.1 Shared Entities (all three files)

---

#### `FILE_ID` — Global Message 0 ✅
One record per file. Root anchor for the entire file.

| Field # | Attribute | Type | Decoded Value | Notes |
|---|---|---|---|---|
| 0 | `type` | enum (uint8) | `32`=monitoring_b / `44`=metrics / `49`=sleep | Distinguishes file domain |
| 1 | `manufacturer` | uint16 | `1` = Garmin | |
| 2 | `product` / `garmin_product` | uint16 | `2772` | Garmin Venu 2 / FR265 range |
| 3 | `serial_number` | uint32 | `3339272482` | Device unique key |
| 4 | `time_created` | uint32 (FIT epoch) | `1041462000` → 2022-12-31 23:00 UTC | |
| 5 | `number` | uint16 | 67 / 517 / 68 | File sequence counter |

---

#### `DEVICE_INFO` — Global Message 23 ✅
One record per file. Describes the recording hardware at capture time.

| Field # | Attribute | Type | Decoded Value |
|---|---|---|---|
| 253 | `timestamp` | uint32 | 2022-12-31 23:00 UTC |
| 2 | `manufacturer` | uint16 | 1 (Garmin) |
| 3 | `serial_number` | uint32 | 3339272482 |
| 4 | `garmin_product` | uint16 | 2772 |
| 5 | `software_version` | uint16 | 500 → firmware 5.00 |

---

### 2.2 WELLNESS.fit Entities (Global Message 10 = monitoring_b)

---

#### `SOFTWARE` — Global Message 35 ✅
One record. Application software layer version separate from device firmware.

| Field # | Attribute | Type | Value |
|---|---|---|---|
| 3 | `version` | uint16 | `480` → v4.80 |

---

#### `MONITORING_INFO` — Global Message 103 ✅
Two records (one per activity type context). Provides personalised calibration coefficients for converting raw cycles to distance and calories in downstream `MONITORING` records.

| Field # | Attribute | Type | Decoded Value | Notes |
|---|---|---|---|---|
| 253 | `timestamp` | uint32 | 2022-12-31 23:00 UTC | |
| 0 | `local_timestamp` | uint32 | 2023-01-01 00:00 local | Device local time |
| 1 | `activity_type` | uint8[2] | `[6,1]` | Generic + running |
| 3 | `cycles_to_distance` | uint32[2] (scaled) | `796138878` → 1.51 m/cycle, 2.43 m/cycle | Per activity type |
| 4 | `cycles_to_calories` | uint32[2] (scaled) | `62914844` → 0.057 kcal/cycle, 0.192 kcal/cycle | Per activity type |
| 5 | `resting_metabolic_rate` | uint16 | `2314` kcal/day (first record), `2308` (second) | Personalised BMR |
| 7 | `unknown_7` | uint64 | `28561532525050` | Garmin internal; packed calibration data |
| 8 | `unknown_8` | uint8 | `1` | |

---

#### `MONITORING` — Global Message 55 ✅
**222 records.** Core intraday activity time-series. Multiple layout variants defined via FIT definition messages within the file (local message numbers 4, 5, 0 all map to global 55 with different field subsets).

| Field # | Attribute | Type | Unit | Notes |
|---|---|---|---|---|
| 253 | `timestamp` | uint32 | FIT epoch s | Full timestamp (present in ~1/3 of records) |
| 26 | `timestamp_16` | uint16 | s (low 16 bits) | Compact timestamp offset from last full ts |
| 24 | `current_activity_type_intensity` | byte | — | Packed: bits[7:5]=activity_type, bits[4:0]=intensity |
| 19 | `active_time` | uint32 | ms | Active milliseconds in window; e.g. 60000=60s |
| 3 | `cycles` | uint32 | cycles (scaled) | Cumulative stride/pedal cycles |
| 4 | `distance` | uint32 | mm | Cumulative distance (÷1000 = metres) |
| 27 | `heart_rate` | uint8 | bpm | Instantaneous OHR reading; range observed: 24–119 bpm |
| 29 | `active_calories` | uint16 | kcal | Active energy (present in daily rollup records) |
| 2 | `total_cycles` (steps) | uint32 | cycles | Daily cumulative total; seen 34737 steps |
| 5 | `activity_type` | uint8 | enum | Activity category |
| 35 | `unknown_35` | uint32 | — | Garmin internal |
| 36 | `unknown_36` | uint32 | — | Garmin internal |
| 37 | `unknown_37` | uint16 | — | Garmin internal |
| 38 | `unknown_38` | uint16 | — | Garmin internal |

**Observed data range (decoded):**  
- Heart rate: 24–119 bpm across session  
- Steps (daily total): 34,737  
- Active time per window: 60,000 – 2,040,000 ms  
- Distance (daily): 1,140,000 mm = 1,140 m cumulative  

---

#### `STRESS_LEVEL` — Global Message 227 ✅
**181 records.** Garmin stress score derived from HRV analysis, sampled approximately every 3 minutes. Field 2 (body battery) is also present.

| Field # | Attribute | Type | Unit | Notes |
|---|---|---|---|---|
| 1 | `stress_level_time` | uint32 | FIT epoch | Sample timestamp |
| 0 | `stress_level_value` | sint16 | 0–100 | Stress score; `65534`/`65535` = insufficient data |
| 2 | `body_battery_level` | uint8 | 0–100 | Garmin Body Battery energy level |

**Observed value ranges:**
- Stress: 24–94 (valid readings); many records show 65534 (no data, device at rest)
- Body battery: 164–247 (raw uint8; Garmin stores inverted/offset — true value = 255 - raw; range ~8–91%)

---

#### `OHR_SETTINGS` — Global Message 188 ✅
**2 records.** Optical Heart Rate sensor configuration snapshots (start and end of session).

| Field # | Attribute | Type | Value |
|---|---|---|---|
| 253 | `timestamp` | uint32 | 2022-12-31 23:00 / 2023-01-01 00:44 UTC |
| 0 | `enabled` | enum | `1` = on |

---

#### `EVENT` — Global Message 21 ✅
**37 records.** Device lifecycle markers: activity start/stop, sync events, intensity transitions.

| Field # | Attribute | Type | Notes |
|---|---|---|---|
| 253 | `timestamp` | uint32 | Event time |
| 0 | `event` | uint8 | Event type code (54 = timer event observed) |
| 1 | `event_type` | uint8 | `3` = marker |
| 2 | `data` | uint16 | Event payload (1, 3, 4, 7, 10, 11 seen) |
| 14 | `unknown_14` | uint8 | 0 or 8 (activity context flag) |
| 15 | `local_timestamp` | uint32 | Local device time of event |

---

#### `HRV_RAW` — Global Message 233 ❌ (Garmin proprietary)
**181 records.** Raw HRV-related packed data emitted alongside each stress sample. Field 2 holds a 4-byte packed value whose internal structure is Garmin proprietary. Binary analysis shows values cycle through a small set of constants (`268457044`, `402653194`, `537083914`, `671088640`, `3773042748`, `4160749602`, `4160749584`), suggesting a state machine or encoded sensor reading, not raw RR intervals.

| Field # | Attribute | Type | Confidence |
|---|---|---|---|
| 2 | `packed_hrv_data` | byte[4] | ❌ Structure unknown |

---

#### `ACTIVITY_LOG` — Global Message 24 ❌ (Garmin proprietary)
**36 records.** 22-byte internal event log. Binary decode shows:
- Bytes 0–3: FIT timestamp (confirmed)
- Byte 4: event subtype flag (0x00, 0x01, 0x04 observed)
- Bytes 5–8: occasionally ASCII-like codes (e.g. `SUK`, `RXMC`) — likely activity or sync codes
- Bytes 9–10: uint16 counter or payload
- Bytes 11–14: secondary timestamp or reference pointer
- Bytes 15–21: padding / zeros

| Attribute | Confidence |
|---|---|
| Timestamp (bytes 0–3) | ✅ |
| Event subtype (byte 4) | ⚠️ |
| ASCII codes (bytes 5–8) | ⚠️ likely activity identifiers |
| Secondary fields | ❌ |

---

#### `HR_SUMMARY` — Global Message 211 ❌ (Garmin proprietary)
**1 record.** End-of-session record containing two uint8 values: `77` and `88` bpm. Consistent with a session min/max or resting/peak heart rate summary.

| Field # | Attribute | Inferred Meaning | Value |
|---|---|---|---|
| 253 | `timestamp` | Session end time | 2023-01-01 00:44 UTC |
| 0 | `min_heart_rate` | Minimum HR | 77 bpm ⚠️ |
| 1 | `max_heart_rate` | Maximum HR | 88 bpm ⚠️ |

---

#### `MONITORING_DAILY_SUMMARY` — Global Message 55 (layout variant) ✅
**2 records** at end of WELLNESS.fit using a distinct field definition (fields 253, 2, 3, 4, 19, 29, 5). These are daily rollup totals, not intraday samples.

| Field # | Attribute | Value |
|---|---|---|
| 253 | `timestamp` | 2023-01-01 00:44 UTC |
| 2 | `total_cycles` | 34,737 steps |
| 3 | `total_distance` | 460 (raw) → ~27.6 m (scaled) |
| 4 | `total_active_time` | 2,040,000 ms = 34 min active |
| 19 | `active_time_minutes` | 98 minutes |
| 29 | `active_calories` | 181 kcal |
| 5 | `activity_type` | 0 or 6 |

---

### 2.3 METRICS.fit Entities (Global Message 44 = body metrics)

---

#### `FILE_CREATOR` — Global Message 49 ✅
One record. Identifies the software version that generated the file.

| Field # | Attribute | Type | Value |
|---|---|---|---|
| 0 | `software_version` | uint16 | `500` → v5.00 |
| 1 | `hardware_version` | uint8 | `255` (null) |

---

#### `BODY_COMPOSITION` — Global Message 229 ⚠️ (Garmin proprietary, partially decoded)
**1 record.** Garmin body composition snapshot. Global message 229 is not in the open FIT SDK. Field semantics inferred by cross-referencing Garmin Connect output format and data value ranges.

| Field # | Attribute | Type | Raw Value | Inferred Value | Confidence |
|---|---|---|---|---|---|
| 0 | `timestamp` | uint32 | `1041462000` | 2022-12-31 23:00 UTC | ✅ |
| 1 | `unknown_1` | sint32 | `692443` | Unknown (not weight in standard units) | ❌ |
| 2 | `weight` | uint16 | `370` | 37.0 (unit uncertain: 0.1 kg → 37.0 kg, or scaled differently) | ⚠️ |
| 3 | `body_fat_percent` | sint8 | `55` | 55 (direct % or 0.1% scaled → 5.5%) | ⚠️ |
| 4 | `hydration_percent` | sint8 | `0` | 0% or null | ⚠️ |
| 5 | `unknown_5` | enum | `255` | Null/invalid | ❌ |
| 6 | `unknown_6` | enum | `255` | Null/invalid | ❌ |
| 7 | `physique_rating` | enum | `5` | Physique rating 5/9 (Garmin scale) | ⚠️ |
| 8 | `metabolic_age` | enum | `0` | 0 or null | ⚠️ |
| 9 | `visceral_fat_rating` | enum | `0` | 0 (low, no visceral fat detected) | ⚠️ |

---

#### `METRICS_WINDOW` — Global Message 241 ❌ (Garmin proprietary)
**1 record.** Two timestamps exactly 1 hour apart. Likely defines the HRV/recovery assessment window for the body metrics calculation.

| Field # | Attribute | Value |
|---|---|---|
| 253 | `window_start` | 2022-12-31 23:00 UTC |
| 0 | `window_end` | 2023-01-01 00:00 UTC |

---

### 2.4 SLEEP_DATA.fit Entities (Global Message 49 = sleep)

---

#### `SLEEP_SESSION` — Global Message 273 ⚠️ (Garmin proprietary, timestamps confirmed)
**1 record.** Top-level sleep session header.

| Field # | Attribute | Type | Raw Value | Decoded |
|---|---|---|---|---|
| 253 | `start_time` | uint32 | `1041462060` | 2022-12-31 23:01:00 UTC ✅ |
| 2 | `end_time` | uint32 | `1041465660` | 2023-01-01 00:01:00 UTC ✅ |
| 1 | `epoch_length_seconds` | uint16 | `60` | 60-second epoch windows ✅ |
| 0 | `assessment_algorithm` | uint8 | `2` | Algorithm type 2 ⚠️ |

**Derived:** Total session duration = 3,600 seconds = 1.00 hour exactly.

---

#### `SLEEP_EPOCH` — Global Message 275 ⚠️ (timestamps confirmed, stage value inferred)
**19 records.** Sleep stage classification events, emitted at irregular intervals throughout the session.

| Field # | Attribute | Type | Notes |
|---|---|---|---|
| 253 | `epoch_timestamp` | uint32 | ✅ Confirmed timestamps |
| 0 | `sleep_stage` | uint8 | ⚠️ All records = `1`; inferred as Light Sleep (Garmin: 0=Awake, 1=Light, 2=Deep, 3=REM) |

**Epoch timestamp distribution:**

| Epoch # | Time (UTC) | Gap from previous |
|---|---|---|
| 1 | 2022-12-31 23:01 | — (session start) |
| 2 | 2022-12-31 23:05 | 4 min |
| 3 | 2022-12-31 23:06 | 1 min |
| 4 | 2022-12-31 23:08 | 2 min |
| 5 | 2022-12-31 23:11 | 3 min |
| 6 | 2022-12-31 23:14 | 3 min |
| 7 | 2022-12-31 23:18 | 4 min |
| 8 | 2022-12-31 23:23 | 5 min |
| 9 | 2022-12-31 23:25 | 2 min |
| 10 | 2022-12-31 23:29 | 4 min |
| 11 | 2022-12-31 23:53 | **24 min gap** |
| 12–19 | 2023-01-01 00:38–00:45 | 1 min each (8 consecutive) |

> The 45-minute gap between epochs 11 and 12 may indicate a deeper sleep phase (Deep or REM) where the staging algorithm operates at lower resolution, or a device recording gap.

---

#### `SLEEP_SIGNAL_RAW` — Global Message 274 ❌ (Garmin proprietary)
**162 records.** 20-byte raw biometric sensor frames, the underlying signal feed for the sleep staging algorithm. Binary analysis:

- **Bytes 0–15 (16 bytes):** Interpretable as 4× float32 values. Numerical ranges and sign patterns are consistent with accelerometer/gyroscope axis readings (values in range –763087 to +123608608 in raw float, which normalise to plausible g-force units depending on scaling).
- **Bytes 16–17 (2 bytes):** uint16, monotonically varying — likely a sample counter or sub-epoch timestamp offset.
- **Byte 18 (1 byte):** Varies — sensor channel or frame type.
- **Byte 19 (1 byte):** Repeating pattern of `0x55` (85), `0x56` (86), `0x57` (87) — highly consistent sensor type or data-quality flag.

| Sub-field | Bytes | Inferred Meaning | Confidence |
|---|---|---|---|
| `sensor_axes[0..3]` | 0–15 | 4-axis accel/gyro readings (float32 LE) | ⚠️ |
| `sample_index` | 16–17 | Frame counter or sub-timestamp | ⚠️ |
| `channel_id` | 18 | Sensor channel selector | ❌ |
| `frame_type` | 19 | Frame type flag (85/86/87) | ⚠️ |

---

#### `SLEEP_SESSION_END` — Global Message 276 ⚠️
**1 record.** Session close marker with a single timestamp.

| Field # | Attribute | Value |
|---|---|---|
| 253 | `end_timestamp` | 2023-01-01 00:44:00 UTC ✅ |

> Note: This timestamp (00:44) is ~43 minutes after the `SLEEP_SESSION.end_time` (00:01), and aligns exactly with the WELLNESS.fit session end. This marker appears to be a device-level flush event rather than the logical sleep end.

---

## 3. Entity-Relationship Model

```
                    ┌──────────────────────────────────────────────────┐
                    │                  DEVICE                          │
                    │  PK: serial_number = 3339272482                  │
                    │  garmin_product = 2772 · firmware = 5.00        │
                    └──────────────────────┬───────────────────────────┘
                                           │ 1 device : 3 files
              ┌────────────────────────────┼────────────────────────────┐
              │                            │                            │
              ▼                            ▼                            ▼
   ┌─── FILE_ID (WELLNESS) ──┐  ┌── FILE_ID (METRICS) ──┐  ┌── FILE_ID (SLEEP) ──┐
   │  type=monitoring_b      │  │  type=44               │  │  type=49            │
   │  file_num=67            │  │  file_num=517          │  │  file_num=68        │
   └────────────┬────────────┘  └──────────┬─────────────┘  └────────┬────────────┘
                │                           │                          │
   ┌────────────┼───────────┐    ┌──────────┼──────┐        ┌────────┼───────────┐
   │            │           │    │          │      │        │        │           │
   ▼            ▼           ▼    ▼          ▼      ▼        ▼        ▼           ▼
SOFTWARE   MONITORING   STRESS  FILE_   BODY_   METRICS  SLEEP_  SLEEP_    SLEEP_
(1:1)      _INFO (1:2)  _LEVEL  CREATOR COMPOS. _WINDOW  SESSION EPOCH     SIGNAL
                        (1:N)   (1:1)   (1:1)   (1:1)    (1:1)   (1:N=19) _RAW
                                                                            (1:N=162)
   │            │
   ▼            ▼
OHR_       MONITORING
SETTINGS   (1:N=222)  ◄── calibrated by ── MONITORING_INFO
(1:2)                     (activity_type join)
   │
   ▼
EVENT
(1:N=37)
   │
   ├── HRV_RAW (1:N=181, interleaved with STRESS_LEVEL)
   ├── ACTIVITY_LOG (1:N=36)
   └── HR_SUMMARY (1:1)
```

---

## 4. Cardinality Summary

| Parent | Child | Cardinality | Join Key | Confidence |
|---|---|---|---|---|
| `DEVICE` | `FILE_ID` | 1 : 3 | `serial_number` | ✅ |
| `FILE_ID` | `DEVICE_INFO` | 1 : 1 | implicit (same file) | ✅ |
| `FILE_ID` (WELLNESS) | `SOFTWARE` | 1 : 1 | implicit | ✅ |
| `FILE_ID` (WELLNESS) | `MONITORING_INFO` | 1 : 2 | `timestamp` | ✅ |
| `FILE_ID` (WELLNESS) | `MONITORING` | 1 : 222 | `timestamp` / `timestamp_16` | ✅ |
| `FILE_ID` (WELLNESS) | `STRESS_LEVEL` | 1 : 181 | `stress_level_time` | ✅ |
| `FILE_ID` (WELLNESS) | `OHR_SETTINGS` | 1 : 2 | `timestamp` | ✅ |
| `FILE_ID` (WELLNESS) | `EVENT` | 1 : 37 | `timestamp` | ✅ |
| `FILE_ID` (WELLNESS) | `HRV_RAW` | 1 : 181 | interleaved with STRESS_LEVEL | ❌ |
| `FILE_ID` (WELLNESS) | `ACTIVITY_LOG` | 1 : 36 | `timestamp` (bytes 0–3) | ⚠️ |
| `FILE_ID` (WELLNESS) | `HR_SUMMARY` | 1 : 1 | `timestamp` | ⚠️ |
| `MONITORING_INFO` | `MONITORING` | 1 : N | `activity_type` | ✅ |
| `FILE_ID` (METRICS) | `FILE_CREATOR` | 1 : 1 | implicit | ✅ |
| `FILE_ID` (METRICS) | `BODY_COMPOSITION` | 1 : 1 | `timestamp` | ⚠️ |
| `FILE_ID` (METRICS) | `METRICS_WINDOW` | 1 : 1 | `timestamp` | ❌ |
| `FILE_ID` (SLEEP) | `SLEEP_SESSION` | 1 : 1 | `timestamp` | ⚠️ |
| `SLEEP_SESSION` | `SLEEP_EPOCH` | 1 : 19 | `epoch_timestamp` | ⚠️ |
| `SLEEP_SESSION` | `SLEEP_SIGNAL_RAW` | 1 : 162 | implicit sequence | ❌ |
| `SLEEP_SESSION` | `SLEEP_SESSION_END` | 1 : 1 | `end_timestamp` | ✅ |

---

## 5. Cross-File Temporal Alignment

All three files record the same device session, aligned on the same FIT epoch anchor:

```
23:00 UTC                23:01       23:29       23:53       00:01  00:44 UTC
  │                        │           │           │            │      │
  ├─ WELLNESS.fit ─────────────────────────────────────────────────────┤
  │  monitoring starts    OHR on    stress samples                  close
  │
  ├─ METRICS.fit ──┤
  │  body comp (1 record, 1-hr window: 23:00–00:00)
  │
  └─ SLEEP_DATA.fit ──────────────────────────────────────────┤
     sleep session: 23:01 → 00:01 (1 hour)              session end
     19 sleep epochs · 162 raw signal frames
```

---

## 6. Limitations and Proprietary Boundaries

| Entity / Field | Limitation |
|---|---|
| `BODY_COMPOSITION` (global 229) | Garmin proprietary message not in open FIT SDK. Field f1 (sint32=692443) has no known semantic. Weight/body-fat field offsets inferred from value ranges only — **do not use for clinical purposes**. |
| `SLEEP_SIGNAL_RAW` (global 274) | 20-byte sensor frame structure is entirely proprietary. Float32 interpretation of bytes 0–15 is plausible but unconfirmed. Garmin does not publish the sleep sensor algorithm. |
| `SLEEP_EPOCH` stage values | All 19 epochs record stage=`1`. Whether `1` maps to Light Sleep (most common Garmin convention) cannot be verified without Garmin's proprietary sleep stage enumeration table. |
| `HRV_RAW` (global 233) | 4-byte packed values cycle through a small set of constants. Not decodable as standard RR intervals. Garmin internal state or index data. |
| `METRICS_WINDOW` (global 241) | Purpose inferred from timestamp pair only. |
| `ACTIVITY_LOG` (global 24) | ASCII code snippets (`SUK`, `RXMC`) suggest internal activity identifiers. No public mapping exists. |
