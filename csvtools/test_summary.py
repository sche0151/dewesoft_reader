"""Place in csvtools beside the graphers and run with Python 3.10+ and pandas 2+."""
from pathlib import Path
import re
import sys

import numpy as np
import pandas as pd

# 1. Input folders and measurement settings
PROJECT_ROOT = Path(r"C:/Users/shang/Desktop/Ausnet - P02616733 - 252108466")
ELECTRICAL_ROOT = PROJECT_ROOT / "Dewesoft"
DATALOGGER_ROOT = PROJECT_ROOT / "Datalogger"
PEAK_CUTOFF_KA = 1.0
ONSET_RATE_C_PER_S = 300.0
QUIET_RATE_C_PER_S = 200.0
QUIET_INTERVALS = 10
POST_TRIGGER_S = 45.0

reader_dir = Path(__file__).resolve().parents[1] / "DWDataReader/examples/Python"
sys.path.insert(0, str(reader_dir))
from dxd_analysis import calculate_current_metrics, detect_event

COMMON = ["Test number", "Source file"]
ELECTRICAL = ["Phase", "Peak current (kA)", "Event duration (ms)",
              "Event RMS (kA)", "Full I²t (kA²s)"]
THERMAL = ["Channel", "Initial (°C)", "Trend peak (°C)", "Trend rise (K)"]


# 2. Shunt selection, per-phase detection, and current measurements
def middle_four_cycle_rms_ka(event_ka):
    """Estimate RMS from the peak-to-peak spans of the middle four complete cycles."""
    current = np.asarray(event_ka, dtype=float)

    # Each index is the first positive sample after a non-positive sample.
    crossings = np.flatnonzero((current[:-1] <= 0) & (current[1:] > 0)) + 1
    cycle_count = len(crossings) - 1
    if cycle_count < 4:
        return np.nan

    first = (cycle_count - 4) // 2
    boundaries = crossings[first:first + 5]

    spans_ka = [
        np.ptp(current[start:end])
        for start, end in zip(boundaries[:-1], boundaries[1:])
    ]
    return float(np.mean(spans_ka) / (2 * np.sqrt(2)))

def electrical_rows(path):
    df = pd.read_csv(path)
    clock = pd.to_datetime(df["Time (Australia/Sydney)"], utc=True, format="mixed")
    shunt = next((s for s in ("80kA", "40kA") if any(s in c for c in df)), None)
    if shunt is None:
        raise ValueError("no shunt range found")

    for phase in ("Red", "White", "Blue"):
        col = f"{shunt} Shunt {phase} [kA]"
        if col not in df:
            continue
        current = pd.to_numeric(df[col], errors="coerce")
        valid = current.notna()
        if not valid.any():
            continue
        # Allow empty leading/trailing rows. An internal gap has unknown current.
        current = current.loc[valid.idxmax():valid[::-1].idxmax()]
        amps = current.to_numpy(dtype=float) * 1000
        times = clock.loc[current.index]
        seconds = (times - times.iloc[0]).dt.total_seconds().to_numpy()
        gaps = np.diff(seconds)
        if (not gaps.size or not np.isfinite(amps).all()
                or not np.isfinite(seconds).all() or np.any(gaps <= 0)):
            print(f"{path.name}, {phase}: invalid samples or timestamps")
            continue
        if np.max(np.abs(amps)) < PEAK_CUTOFF_KA * 1000:
            continue

        rate = 1 / np.median(gaps)
        bounds, status = detect_event(amps, rate)
        if status != "OK":
            print(f"{path.name}, {phase}: {status}")
        row = {"Phase": phase}
        if bounds is not None:
            # Use observed time intervals for integration and the nominal rate for detection.
            m = calculate_current_metrics(amps, seconds, True, rate, *bounds)
            start, end = bounds
            event_rms_ka = middle_four_cycle_rms_ka(amps[start:end] / 1000)
            row.update(zip(ELECTRICAL[1:], (
                m["peak_current_a"] / 1000, m["duration_s"] * 1000,
                m["rms_current_a"] / 1000, m["i2t_a2s"] / 1_000_000,
            )))
        yield row


# 3. Common logger trigger and per-channel thermal measurements
def thermal_rows(path):
    df = pd.read_csv(path, skiprows=11)
    cols = [col for col in df if col.endswith("[C]")]
    if not cols:
        raise ValueError("no temperature channels")
    temps = df[cols].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    clock = pd.to_datetime(df["Time"], format="%H:%M:%S.%f")
    if clock.isna().any():
        raise ValueError("missing logger timestamps")
    midnight = clock.diff() < pd.Timedelta(hours=-12)
    clock += pd.to_timedelta(midnight.cumsum(), unit="D")
    dt = clock.diff().dt.total_seconds()
    rates = temps.diff().abs().div(dt.where(dt > 0), axis=0)
    triggered = rates.gt(ONSET_RATE_C_PER_S).any(axis=1)
    if not triggered.any():
        print(f"{path.name}: no logger trigger")
        for col in cols:
            yield {"Channel": col}
        return

    trigger = clock.loc[triggered.idxmax()]
    before = clock < trigger
    end = trigger + pd.Timedelta(seconds=POST_TRIGGER_S)
    for col in cols:
        initial = temps.loc[before, col].mean()
        quiet = (clock.shift() >= trigger) & rates[col].le(QUIET_RATE_C_PER_S)
        confirmed = quiet.rolling(QUIET_INTERVALS).sum().eq(QUIET_INTERVALS)
        peak = np.nan
        if confirmed.any():
            settled = clock.shift(QUIET_INTERVALS).loc[confirmed.idxmax()]
            peak = temps.loc[clock.between(max(trigger, settled), end), col].max()
        yield {"Channel": col, "Initial (°C)": initial,
               "Trend peak (°C)": peak, "Trend rise (K)": peak - initial}


# 4. Independent folder scans and CSV output
def write_summary(folder, output, measure, columns):
    rows = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".csv":
            continue
        match = re.search(r"test[ _-]*(\d+)", path.stem, flags=re.IGNORECASE)
        source = {"Test number": match.group(1) if match else "", "Source file": path.name}
        try:
            rows.extend([{**source, **row} for row in measure(path)])
        except (KeyError, ValueError, OSError) as exc:
            print(f"Skipping {path.name}: {exc}")
    pd.DataFrame(rows, columns=COMMON + columns).to_csv(output, index=False, encoding="utf-8-sig")
    print(f"Saved {len(rows)} rows to {output}")


if __name__ == "__main__":
    if not np.isfinite(PEAK_CUTOFF_KA) or PEAK_CUTOFF_KA < 0:
        raise ValueError("PEAK_CUTOFF_KA must be finite and non-negative")
    write_summary(ELECTRICAL_ROOT, PROJECT_ROOT / "electrical_summary.csv", electrical_rows, ELECTRICAL)
    write_summary(DATALOGGER_ROOT, PROJECT_ROOT / "datalogger_summary.csv", thermal_rows, THERMAL)
