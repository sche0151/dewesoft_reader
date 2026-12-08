"""UI-independent single-recording review state and manual-window calculations."""
from dataclasses import replace
import math
import numpy as np

from dxd_analysis import calculate_current_metrics, calculate_voltage_rms, sample_widths
from dxd_processing import CurrentMetrics, PhaseAnalysis, analyse_recording, _sample_rate
from dxd_recording import LoadedRecording
from dxd_settings import ProcessingSettings


def sample_edges(result: PhaseAnalysis, base_rate_hz: float) -> np.ndarray:
    if result.current is None:
        raise ValueError("This phase has no usable current channel.")
    signal = result.current.require_signal()
    rate = _sample_rate(signal, base_rate_hz)
    widths = sample_widths(signal.timestamps, rate, signal.is_async)
    return np.append(signal.timestamps, signal.timestamps[-1] + widths[-1])


def _nearest_edge(edges: np.ndarray, value: float) -> int:
    right = int(np.searchsorted(edges, value))
    if right == 0:
        return 0
    if right == edges.size:
        return edges.size - 1
    return right - 1 if value - edges[right - 1] <= edges[right] - value else right


def manual_result(original: PhaseAnalysis, base_rate_hz: float,
                  start_s: float, end_s: float) -> PhaseAnalysis:
    """Snap to sample edges and measure [start, end); never edit original arrays."""
    if not math.isfinite(start_s) or not math.isfinite(end_s) or start_s >= end_s:
        raise ValueError("Start must be finite and earlier than end.")
    edges = sample_edges(original, base_rate_hz)
    tolerance = 1e-9
    if start_s < edges[0] - tolerance or end_s > edges[-1] + tolerance:
        raise ValueError("The review window must lie within the current recording.")
    start = _nearest_edge(edges, start_s)
    end = _nearest_edge(edges, end_s)
    if start >= end:
        raise ValueError("Select at least one sample.")
    current = original.current.require_signal()
    rate = _sample_rate(current, base_rate_hz)
    remove = {"NO_EVENT_DETECTED", "EVENT_SHORTER_THAN_MINIMUM", "NO_PRE_EVENT_VOLTAGE",
              "EVENT_START_AT_RECORD_BOUNDARY", "EVENT_END_AT_RECORD_BOUNDARY"}
    statuses = [status for status in original.statuses if status not in remove]
    statuses.append("MANUAL_EVENT_WINDOW")
    if start == 0:
        statuses.append("EVENT_START_AT_RECORD_BOUNDARY")
    if end == current.values.size:
        statuses.append("EVENT_END_AT_RECORD_BOUNDARY")
    metrics = CurrentMetrics(**calculate_current_metrics(
        current.values, current.timestamps, current.is_async, rate, start, end))
    result = replace(original, event=(start, end), metrics=metrics, sample_rate_hz=rate,
                     statuses=statuses, voltage_rms_v=None, voltage_rms_start_s=None,
                     voltage_rms_end_s=None)
    if result.voltage is not None and result.voltage.signal is not None:
        voltage = result.voltage.signal
        try:
            result.voltage_rms_v = calculate_voltage_rms(
                voltage.values, voltage.timestamps, metrics.start_time_s, base_rate_hz, voltage.is_async)
            result.voltage_rms_start_s = float(voltage.timestamps[0])
            result.voltage_rms_end_s = metrics.start_time_s
        except ValueError as exc:
            result.statuses.append(str(exc))
    return result


class ReviewSession:
    """Automatic results plus optional independent overrides for each phase.

    A new settings snapshot creates a new session on the same loaded recording.
    This explicitly clears manual windows rather than applying stale indices to
    a newly selected current source.
    """
    def __init__(self, recording: LoadedRecording, settings: ProcessingSettings):
        self.recording = recording
        self.settings = settings
        self.automatic = {r.phase: r for r in analyse_recording(recording, settings)}
        self.overrides: dict[str, PhaseAnalysis] = {}

    def result(self, phase: str) -> PhaseAnalysis:
        return self.overrides.get(phase, self.automatic[phase])

    def results(self) -> list[PhaseAnalysis]:
        return [self.result(phase.phase) for phase in self.recording.phases]

    def set_window(self, phase: str, start_s: float, end_s: float) -> None:
        self.overrides[phase] = manual_result(
            self.automatic[phase], self.recording.base_rate_hz, start_s, end_s)

    def reset_window(self, phase: str) -> None:
        self.overrides.pop(phase, None)
