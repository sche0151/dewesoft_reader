"""Analyse an already-loaded recording without file or native-library access.

Calling analyse_recording repeatedly creates independent results while reusing
the same read-only signals. Detector and measurement functions are unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import numpy as np

from dxd_analysis import calculate_current_metrics, calculate_voltage_rms, ct_is_usable, detect_event
from dxd_recording import LoadedChannel, LoadedRecording, PhaseChannels, Signal
from dxd_settings import ProcessingSettings

EXPECTED_SAMPLE_RATE_HZ = 20_000.0


@dataclass(frozen=True)
class CurrentMetrics:
    start_time_s: float
    end_time_s: float
    duration_s: float
    peak_current_a: float
    rms_current_a: float
    i2t_a2s: float


@dataclass(frozen=True)
class CurrentSelection:
    channel: LoadedChannel | None
    source: str
    reason: str
    ct_peak_a: float | None


@dataclass
class PhaseAnalysis:
    filename: str
    phase: str
    settings: ProcessingSettings
    current: LoadedChannel | None = None
    voltage: LoadedChannel | None = None
    current_source: str = ""
    selection_reason: str = ""
    ct_peak_a: float | None = None
    sample_rate_hz: float | None = None
    event: tuple[int, int] | None = None
    metrics: CurrentMetrics | None = None
    voltage_rms_v: float | None = None
    voltage_rms_start_s: float | None = None
    voltage_rms_end_s: float | None = None
    statuses: list[str] = field(default_factory=list)


def select_current_channel(ct: LoadedChannel | None, shunt: LoadedChannel | None,
                           threshold_a: float) -> CurrentSelection:
    """Apply the existing CT preference to loaded candidates, without I/O."""
    ct_peak = None
    if ct is None:
        reason = "CT_MISSING"
    else:
        try:
            signal = ct.require_signal()
            ct_peak = float(np.max(np.abs(signal.values)))
            if ct_is_usable(signal.values, threshold_a):
                return CurrentSelection(ct, "C.T.", "CT_MEETS_THRESHOLD", ct_peak)
            reason = "CT_FLAT" if ct_peak == 0 else "CT_BELOW_THRESHOLD"
        except Exception as exc:
            reason = f"CT_READ_ERROR:{exc}"
    if shunt is not None:
        try:
            shunt.require_signal()
            return CurrentSelection(shunt, "Shunt", reason, ct_peak)
        except Exception as exc:
            reason += f";SHUNT_READ_ERROR:{exc}"
    else:
        reason += ";NO_SHUNT_CHANNEL"
    return CurrentSelection(None, "", reason, ct_peak)


def _sample_rate(signal: Signal, base_rate: float) -> float:
    """Preserve the detector's existing uniform-current requirement."""
    dt = np.diff(signal.timestamps)
    interval = float(np.median(dt)) if dt.size else 1.0 / base_rate
    if dt.size and not np.allclose(dt, interval, rtol=1e-5, atol=1e-9):
        raise ValueError("NONUNIFORM_CURRENT_TIMESTAMPS")
    return 1.0 / interval


def _analyse_phase(recording: LoadedRecording, channels: PhaseChannels,
                   settings: ProcessingSettings) -> PhaseAnalysis:
    selection = select_current_channel(channels.ct, channels.shunt, settings.ct_min_peak_a)
    result = PhaseAnalysis(
        filename=recording.path.name, phase=channels.phase, settings=settings,
        current=selection.channel, voltage=channels.voltage,
        current_source=selection.source, selection_reason=selection.reason,
        ct_peak_a=selection.ct_peak_a, statuses=list(channels.warnings),
    )
    if selection.source == "Shunt":
        result.statuses.append("SHUNT_FALLBACK")
    voltage = None
    if channels.voltage is not None:
        try:
            voltage = channels.voltage.require_signal()
        except Exception as exc:
            result.statuses.append(f"VOLTAGE_READ_ERROR:{exc}")
    else:
        result.statuses.append("NO_VOLTAGE_CHANNEL")
    if selection.channel is None:
        result.statuses.append("NO_USABLE_CURRENT_CHANNEL")
        return result

    current = selection.channel.require_signal()
    try:
        rate = _sample_rate(current, recording.base_rate_hz)
        result.sample_rate_hz = rate
        if not math.isclose(rate, EXPECTED_SAMPLE_RATE_HZ, rel_tol=0.0, abs_tol=1.0):
            result.statuses.append(f"UNEXPECTED_SAMPLE_RATE_{rate:g}Hz")
        event, status = detect_event(current.values, rate, settings.detection_config())
        if event is None:
            result.statuses.append(status)
            return result
        result.event = event
        if status != "OK":
            result.statuses.append(status)
        start, end = event
        if start == 0:
            result.statuses.append("EVENT_START_AT_RECORD_BOUNDARY")
        if end == current.values.size:
            result.statuses.append("EVENT_END_AT_RECORD_BOUNDARY")
        result.metrics = CurrentMetrics(**calculate_current_metrics(
            current.values, current.timestamps, current.is_async, rate, start, end))
    except Exception as exc:
        result.statuses.append(f"CURRENT_ANALYSIS_ERROR:{exc}")
        return result

    if voltage is not None:
        try:
            result.voltage_rms_v = calculate_voltage_rms(
                voltage.values, voltage.timestamps, result.metrics.start_time_s,
                recording.base_rate_hz, voltage.is_async)
            result.voltage_rms_start_s = float(voltage.timestamps[0])
            result.voltage_rms_end_s = result.metrics.start_time_s
        except ValueError as exc:
            result.statuses.append(str(exc))
    return result


def analyse_recording(recording: LoadedRecording, settings: ProcessingSettings) -> list[PhaseAnalysis]:
    """Reanalyse loaded samples with new settings, leaving the recording unchanged."""
    return [_analyse_phase(recording, phase, settings) for phase in recording.phases]
