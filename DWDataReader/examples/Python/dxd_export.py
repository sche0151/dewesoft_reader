"""Translate analysis results to the existing CSV format."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import TYPE_CHECKING
from dxd_settings import ProcessingSettings

if TYPE_CHECKING:
    from dxd_processing import PhaseAnalysis

DETECTION_COLUMNS = {
    "rms_window_ms": "Detection RMS Window (ms)",
    "start_fraction_of_peak": "Start Peak Fraction",
    "end_fraction_of_peak": "End Peak Fraction",
    "start_noise_multiplier": "Start Noise Multiplier",
    "end_noise_multiplier": "End Noise Multiplier",
    "start_hold_ms": "Start Hold (ms)",
    "end_hold_ms": "End Hold (ms)",
    "minimum_event_ms": "Minimum Event Duration (ms)",
    "minimum_signal_to_noise": "Minimum Signal to Noise",
}
def settings_columns(settings: ProcessingSettings) -> dict:
    return {"CT Minimum Peak (A)": settings.ct_min_peak_a,
            **{column: getattr(settings, name) for name, column in DETECTION_COLUMNS.items()}}



def empty_row(filename: str, phase: str):
    return {
        "File": filename,
        "Phase": phase,
        "Current Source": "",
        "Current Channel": "",
        "CT Minimum Peak (A)": "",
        **dict.fromkeys(DETECTION_COLUMNS.values(), ""),
        "CT Peak (A)": "",
        "Current Selection Reason": "",
        "Voltage Channel": "",
        "Sample Rate (Hz)": "",
        "Start Time (s)": "",
        "End Time (s)": "",
        "Duration (s)": "",
        "Peak Current (kA)": "",
        "RMS Current (kA)": "",
        "I^2t (A^2 s x10^6)": "",
        "RMS Voltage (V)": "",
        "Voltage RMS Start Time (s)": "",
        "Voltage RMS End Time (s)": "",
        "Status": "",
    }


def write_csv(rows: list[dict], output_path: Path):
    fieldnames = list(empty_row("", "").keys())
    with output_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def to_csv_row(result: PhaseAnalysis) -> dict:
    """Keep display units and missing-value formatting out of the analysis layer."""
    row = empty_row(result.filename, result.phase)
    row.update(settings_columns(result.settings))
    row["Current Source"] = result.current_source
    row["Current Selection Reason"] = result.selection_reason
    row["CT Peak (A)"] = result.ct_peak_a if result.ct_peak_a is not None else ""
    if result.current is not None:
        row["Current Channel"] = result.current.info.name
    if result.voltage is not None:
        row["Voltage Channel"] = result.voltage.info.name
    if result.sample_rate_hz is not None:
        row["Sample Rate (Hz)"] = result.sample_rate_hz
    if result.metrics is not None:
        metrics = result.metrics
        row["Start Time (s)"] = metrics.start_time_s
        row["End Time (s)"] = metrics.end_time_s
        row["Duration (s)"] = metrics.duration_s
        row["Peak Current (kA)"] = metrics.peak_current_a / 1_000.0
        row["RMS Current (kA)"] = metrics.rms_current_a / 1_000.0
        row["I^2t (A^2 s x10^6)"] = metrics.i2t_a2s / 1_000_000.0
    if result.voltage_rms_v is not None:
        row["RMS Voltage (V)"] = result.voltage_rms_v
        row["Voltage RMS Start Time (s)"] = result.voltage_rms_start_s
        row["Voltage RMS End Time (s)"] = result.voltage_rms_end_s
    row["Status"] = ";".join(result.statuses) if result.statuses else "OK"
    return row


def file_error_rows(filename: str, settings: ProcessingSettings, error: Exception) -> list[dict]:
    from dxd_recording import PHASES
    rows = []
    for phase in PHASES:
        row = empty_row(filename, phase)
        row.update(settings_columns(settings))
        row["Status"] = f"FILE_ERROR:{error}"
        rows.append(row)
    return rows
