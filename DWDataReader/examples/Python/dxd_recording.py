"""In-memory recording types. No files, native handles or analysis settings.

All values are in SI units (A or V); timestamps share one recording origin.
Signals own read-only arrays so repeated analyses cannot accidentally edit them.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import numpy as np
from dxd_analysis import validate_signal

PHASES = ("Red", "White", "Blue")


@dataclass(frozen=True)
class ChannelInfo:
    index: int
    name: str
    unit: str
    array_size: int = 1


@dataclass(frozen=True, eq=False)
class Signal:
    values: np.ndarray
    timestamps: np.ndarray
    is_async: bool = False

    def __post_init__(self):
        values = np.array(self.values, dtype=np.float64, copy=True)
        timestamps = np.array(self.timestamps, dtype=np.float64, copy=True)
        validate_signal(values, timestamps)
        values.setflags(write=False)
        timestamps.setflags(write=False)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "timestamps", timestamps)


@dataclass(frozen=True)
class LoadedChannel:
    """Either a signal or a read-error message, preserving channel identity."""
    info: ChannelInfo
    signal: Signal | None = None
    error: str | None = None

    def __post_init__(self):
        if (self.signal is None) == (self.error is None):
            raise ValueError("A loaded channel must contain either a signal or an error")

    def require_signal(self) -> Signal:
        if self.signal is None:
            raise ValueError(self.error)
        return self.signal


@dataclass(frozen=True)
class PhaseChannels:
    phase: str
    ct: LoadedChannel | None = None
    shunt: LoadedChannel | None = None
    voltage: LoadedChannel | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class LoadedRecording:
    path: Path
    base_rate_hz: float
    time_origin_s: float
    phases: tuple[PhaseChannels, ...]
