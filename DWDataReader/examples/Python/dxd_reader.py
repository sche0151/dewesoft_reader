"""DXD loading and native-resource ownership; no measurement settings or detection."""
from __future__ import annotations

import ctypes
from dataclasses import replace
import math
from pathlib import Path
import re
import numpy as np

from DWDataReaderHeader import (
    DWChannel, DWChannelProps, DWChannelType, DWFileInfo, DWMeasurementInfo,
    READER_HANDLE, check_error, decode_bytes, load_library,
)
from dxd_analysis import validate_signal
from dxd_recording import ChannelInfo, LoadedChannel, LoadedRecording, PhaseChannels, Signal, PHASES


def configure_library(library):
    """Declare the ABI used here, particularly 64-bit sample positions."""
    pointer = ctypes.POINTER
    signatures = {
        "DWICreateReader": [pointer(READER_HANDLE)],
        "DWIDestroyReader": [READER_HANDLE],
        "DWIOpenDataFile": [READER_HANDLE, ctypes.c_char_p, pointer(DWFileInfo)],
        "DWICloseDataFile": [READER_HANDLE],
        "DWIGetMeasurementInfo": [READER_HANDLE, pointer(DWMeasurementInfo)],
        "DWIGetChannelListCount": [READER_HANDLE, pointer(ctypes.c_int)],
        "DWIGetChannelList": [READER_HANDLE, pointer(DWChannel)],
        "DWIGetChannelProps": [READER_HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                               pointer(ctypes.c_int)],
        "DWIGetScaledSamplesCount": [READER_HANDLE, ctypes.c_int, pointer(ctypes.c_longlong)],
        "DWIGetScaledSamples": [READER_HANDLE, ctypes.c_int, ctypes.c_longlong, ctypes.c_int,
                                pointer(ctypes.c_double), pointer(ctypes.c_double)],
        "DWGetLastStatus": [pointer(ctypes.c_int), ctypes.c_void_p, pointer(ctypes.c_int)],
    }
    for name, args in signatures.items():
        function = getattr(library, name)
        function.argtypes = args
        function.restype = ctypes.c_int
    return library


def unit_factor_to_si(unit: str, quantity: str) -> float:
    normalized = unit.strip().replace(" ", "").lower().replace("µ", "u").replace("μ", "u")

    if quantity == "current":
        factors = {
            "a": 1.0,
            "ka": 1_000.0,
            "ma": 1e-3,
            "ua": 1e-6,
        }
    elif quantity == "voltage":
        factors = {
            "v": 1.0,
            "kv": 1_000.0,
            "mv": 1e-3,
            "uv": 1e-6,
        }
    else:
        raise ValueError(f"Unknown quantity {quantity!r}")

    if normalized not in factors:
        raise ValueError(f"Unsupported {quantity} unit {unit!r}")
    return factors[normalized]


def choose_phase_channels(channels: list[ChannelInfo], phase: str):
    """Preserve the existing name matching and lowest-index tie breaking."""
    matches = [ch for ch in channels if re.search(rf"\b{re.escape(phase)}\b", ch.name, re.I)]
    cts = [ch for ch in matches if re.search(r"\bC\s*\.?\s*T\s*\.?", ch.name, re.I)]
    shunts = [ch for ch in matches if re.search(r"\bshunt\b", ch.name, re.I)]
    voltages = [ch for ch in matches if re.search(r"\bT\s*\.?\s*X\s*\.?", ch.name, re.I)]
    warnings = []
    for candidates, label in ((cts, "CT"), (shunts, "SHUNT"), (voltages, "TX")):
        if len(candidates) > 1:
            warnings.append(f"MULTIPLE_{label}_CHANNELS")
    ct = min(cts, key=lambda ch: ch.index) if cts else None
    shunt = min(shunts, key=lambda ch: ch.index) if shunts else None
    voltage = min(voltages, key=lambda ch: ch.index) if voltages else None
    return ct, shunt, voltage, tuple(warnings)


class DxdReader:
    """Context-managed native reader for sequential loads.

    Each load closes its file before returning. The returned recording owns its
    samples and remains usable after this reader is destroyed. Do not share a
    reader between threads; analysis of loaded data does not use the reader.
    """

    def __init__(self, library=None):
        self._library = library
        self._handle: READER_HANDLE | None = None

    def __enter__(self) -> DxdReader:
        if self._handle is not None:
            raise RuntimeError("Reader is already open")
        library = self._library if self._library is not None else load_library()
        self._library = configure_library(library)
        handle = READER_HANDLE()
        check_error(self._library, self._library.DWICreateReader(ctypes.byref(handle)))
        self._handle = handle
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        handle, self._handle = self._handle, None
        if handle is not None:
            check_error(self._library, self._library.DWIDestroyReader(handle))

    def _call(self, name: str, *args) -> None:
        if self._handle is None:
            raise RuntimeError("Use DxdReader inside a with block")
        function = getattr(self._library, name)
        check_error(self._library, function(self._handle, *args))

    def load_recording(self, path: Path) -> LoadedRecording:
        """Read all phase candidates once, including CT and shunt for reselection."""
        path = Path(path)
        info = DWFileInfo()
        self._call("DWIOpenDataFile", str(path).encode("utf-8"), ctypes.byref(info))
        try:
            return self._read_open_recording(path)
        finally:
            self._call("DWICloseDataFile")

    def _channel_list(self) -> list[ChannelInfo]:
        count = ctypes.c_int()
        self._call("DWIGetChannelListCount", ctypes.byref(count))
        native_channels = (DWChannel * count.value)()
        self._call("DWIGetChannelList", native_channels)
        return [ChannelInfo(ch.index, decode_bytes(ch.name).strip(),
                            decode_bytes(ch.unit).strip(), ch.array_size) for ch in native_channels]

    def _read_signal(self, channel: ChannelInfo, quantity: str) -> Signal:
        if channel.array_size != 1:
            raise ValueError(f"Array channel is not supported: {channel.name!r} (array_size={channel.array_size})")
        count = ctypes.c_longlong()
        self._call("DWIGetScaledSamplesCount", channel.index, ctypes.byref(count))
        if count.value <= 0:
            raise ValueError(f"Channel has no samples: {channel.name!r}")
        if count.value > 2_147_483_647:
            raise ValueError("Channel exceeds the single-read limit; chunked reading is required")
        channel_type = ctypes.c_int()
        value_length = ctypes.c_int(ctypes.sizeof(channel_type))
        self._call("DWIGetChannelProps", channel.index, DWChannelProps.DW_CH_TYPE,
                   ctypes.byref(channel_type), ctypes.byref(value_length))
        channel_type = DWChannelType(channel_type.value)
        if channel_type not in (DWChannelType.DW_CH_TYPE_SYNC, DWChannelType.DW_CH_TYPE_ASYNC):
            raise ValueError(f"Unsupported channel type: {channel_type.name}")
        values = (ctypes.c_double * count.value)()
        times = (ctypes.c_double * count.value)()
        self._call("DWIGetScaledSamples", channel.index, 0, count.value, values, times)
        values = np.ctypeslib.as_array(values)
        times = np.ctypeslib.as_array(times)
        validate_signal(values, times)
        values_si = values * unit_factor_to_si(channel.unit, quantity)
        return Signal(values_si, times, channel_type == DWChannelType.DW_CH_TYPE_ASYNC)

    def _read_open_recording(self, path: Path) -> LoadedRecording:
        info = DWMeasurementInfo()
        self._call("DWIGetMeasurementInfo", ctypes.byref(info))
        base_rate = float(info.sample_rate)
        if not math.isfinite(base_rate) or base_rate <= 0:
            raise ValueError("Invalid measurement sample rate")
        channels = self._channel_list()
        selections = {phase: choose_phase_channels(channels, phase) for phase in PHASES}
        loaded: dict[int, LoadedChannel] = {}
        for ct, shunt, voltage, _ in selections.values():
            for channel, quantity in ((ct, "current"), (shunt, "current"), (voltage, "voltage")):
                if channel is None or channel.index in loaded:
                    continue
                try:
                    loaded[channel.index] = LoadedChannel(channel, signal=self._read_signal(channel, quantity))
                except Exception as exc:
                    # Keep failure information, not native buffers retained by a traceback.
                    loaded[channel.index] = LoadedChannel(channel, error=str(exc))

        origin = min((ch.signal.timestamps[0] for ch in loaded.values() if ch.signal is not None), default=0.0)
        for index, channel in loaded.items():
            if channel.signal is not None:
                signal = channel.signal
                relative = Signal(signal.values, signal.timestamps - origin, signal.is_async)
                loaded[index] = replace(channel, signal=relative)

        def candidate(info: ChannelInfo | None) -> LoadedChannel | None:
            return loaded[info.index] if info is not None else None

        phases = tuple(PhaseChannels(phase, candidate(ct), candidate(shunt), candidate(voltage), warnings)
                       for phase, (ct, shunt, voltage, warnings) in selections.items())
        return LoadedRecording(path, base_rate, float(origin), phases)


def load_recording(path: Path) -> LoadedRecording:
    """Convenience entry point for a single file, closing all native resources."""
    with DxdReader() as reader:
        return reader.load_recording(path)


