"""Analytical checks, selection rules and optional native-reader integration."""
from dataclasses import replace
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

PYTHON_DIR = Path(__file__).resolve().parents[1] / "DWDataReader" / "examples" / "Python"
sys.path.insert(0, str(PYTHON_DIR))
import dxd_analysis as analysis
from dxd_settings import ProcessingSettings, load_settings, save_settings
import process_dxd_folder as processor
import dxd_processing as processing
from dxd_reader import DxdReader, load_recording, unit_factor_to_si
from dxd_recording import ChannelInfo, LoadedChannel, LoadedRecording, PhaseChannels, Signal, PHASES
from dxd_export import DETECTION_COLUMNS, to_csv_row

FS = 20_000.0


class AnalysisTests(unittest.TestCase):
    def test_threshold_and_hold_settings_change_detected_events(self):
        current = np.zeros(3000)
        current[400:600] = 10
        current[600:1000] = 100
        self.assertEqual(analysis.detect_event(current, FS)[0], (400, 1000))
        self.assertEqual(analysis.detect_event(current, FS,
                         analysis.DetectionConfig(start_fraction_of_peak=0.5))[0], (600, 1000))
        self.assertIsNone(analysis.detect_event(current, FS,
                          analysis.DetectionConfig(start_hold_ms=100))[0])
        current[:] = 0
        current[400:600] = 100
        current[800:1000] = 200  # 10 ms gap: merge with 15 ms hold; split with 5 ms.
        self.assertEqual(analysis.detect_event(current, FS)[0], (400, 1000))
        self.assertEqual(analysis.detect_event(current, FS,
                         analysis.DetectionConfig(end_hold_ms=5)), ((800, 1000), "MULTIPLE_EVENTS"))

    def test_rms_window_and_noise_settings_affect_detection(self):
        current = np.zeros(2000)
        current[400:420] = 1000
        cfg = analysis.DetectionConfig(minimum_event_ms=0, start_hold_ms=2)
        self.assertIsNone(analysis.detect_event(current, FS, cfg)[0])
        self.assertEqual(analysis.detect_event(current, FS, replace(cfg, rms_window_ms=5))[0], (400, 420))
        current[:] = 1
        current[400:800] = 10
        self.assertIsNotNone(analysis.detect_event(current, FS)[0])
        self.assertIsNone(analysis.detect_event(current, FS,
                          analysis.DetectionConfig(start_noise_multiplier=20))[0])
        self.assertIsNone(analysis.detect_event(current, FS,
                          analysis.DetectionConfig(minimum_signal_to_noise=20))[0])

    def test_rectangular_event_has_exact_duration_rms_and_i2t(self):
        current = np.zeros(2000)
        current[400:1200] = -1000.0
        bounds, status = analysis.detect_event(current, FS)
        self.assertEqual(bounds, (400, 1200))
        self.assertEqual(status, "OK")
        metrics = analysis.calculate_current_metrics(current, np.arange(2000) / FS, False, FS, *bounds)
        self.assertAlmostEqual(metrics["duration_s"], 0.04)
        self.assertAlmostEqual(metrics["rms_current_a"], 1000.0)
        self.assertAlmostEqual(metrics["peak_current_a"], 1000.0)
        self.assertAlmostEqual(metrics["i2t_a2s"], 40_000.0)

    def test_multiple_events_select_largest_i2_content(self):
        current = np.zeros(5000)
        current[400:800] = 100
        current[2000:2400] = 200
        self.assertEqual(analysis.detect_event(current, FS), ((2000, 2400), "MULTIPLE_EVENTS"))

    def test_adjustable_minimum_and_sample_boundary(self):
        current = np.zeros(2000)
        current[400:440] = 1000  # exactly 2 ms
        for minimum in (0.0, 1.0, 2.0):
            with self.subTest(minimum=minimum):
                self.assertEqual(analysis.detect_event(current, FS, analysis.DetectionConfig(minimum_event_ms=minimum)),
                                 ((400, 440), "OK"))
        # A minimum between two sample boundaries must round up, not down.
        self.assertEqual(analysis.detect_event(current, FS, analysis.DetectionConfig(minimum_event_ms=2.01))[1],
                         "EVENT_SHORTER_THAN_MINIMUM")
        self.assertEqual(analysis.detect_event(current, FS * (1 + 1e-10),
                         analysis.DetectionConfig(minimum_event_ms=2.0))[0], (400, 440))

    def test_flat_short_and_invalid_signals(self):
        self.assertEqual(analysis.detect_event(np.zeros(1000), FS)[1], "NO_EVENT_DETECTED")
        self.assertEqual(analysis.moving_rms(np.zeros(5), 20).size, 5)
        current = np.zeros(2000)
        current[400:440] = 1000
        self.assertEqual(analysis.detect_event(current, FS)[1], "EVENT_SHORTER_THAN_MINIMUM")
        with self.assertRaises(ValueError):
            analysis.detect_event(np.array([0.0, np.nan]), FS)

    def test_async_rms_uses_same_time_weights_as_i2t(self):
        current = np.array([1.0, 3.0, 3.0])
        times = np.array([0.0, 0.001, 0.010])
        m = analysis.calculate_current_metrics(current, times, True, FS, 0, 2)
        self.assertAlmostEqual(m["duration_s"], 0.010)
        self.assertAlmostEqual(m["i2t_a2s"], 0.082)
        self.assertAlmostEqual(m["rms_current_a"], np.sqrt(8.2))

    def test_bad_timestamps_are_rejected(self):
        with self.assertRaises(ValueError):
            analysis.calculate_current_metrics(np.ones(3), np.array([0.0, 0.1, 0.1]), True, FS, 0, 3)

    def test_voltage_uses_all_samples_before_event_and_excludes_event(self):
        voltage = np.array([3.0, 4.0, 1000.0, 2000.0])
        times = np.arange(4) / FS
        self.assertAlmostEqual(analysis.calculate_voltage_rms(voltage, times, times[2], FS), np.sqrt(12.5))
        with self.assertRaisesRegex(ValueError, "NO_PRE_EVENT_VOLTAGE"):
            analysis.calculate_voltage_rms(voltage, times, 0.0, FS)

    def test_async_voltage_clips_last_interval(self):
        voltage = np.array([1.0, 3.0, 1000.0])
        times = np.array([0.0, 0.001, 0.010])
        self.assertAlmostEqual(analysis.calculate_voltage_rms(voltage, times, 0.005, FS, True), np.sqrt(7.4))


def channel(name, values, index=0, times=None, unit="A"):
    values = np.array(values, dtype=float)
    if times is None:
        times = np.arange(values.size) / FS
    return LoadedChannel(ChannelInfo(index, name, unit), Signal(values, times))


class SelectionTests(unittest.TestCase):
    def test_absolute_peak_equality_prefers_ct(self):
        ct = channel("C.T. Red", [-200, 0, 100])
        selected = processing.select_current_channel(ct, channel("Shunt Red", [1000]), 200)
        self.assertIs(selected.channel, ct)
        self.assertEqual(selected.source, "C.T.")
        self.assertEqual(selected.reason, "CT_MEETS_THRESHOLD")

    def test_missing_flat_and_below_threshold_fall_back(self):
        shunt = channel("Shunt Red", [1000])
        for values, reason in [(None, "CT_MISSING"), ([0, 0], "CT_FLAT"), ([199, -150], "CT_BELOW_THRESHOLD")]:
            ct = channel("C.T. Red", values) if values is not None else None
            with self.subTest(reason=reason):
                selected = processing.select_current_channel(ct, shunt, 200)
                self.assertIs(selected.channel, shunt)
                self.assertEqual(selected.reason, reason)

    def test_no_shunt_does_not_reuse_rejected_ct(self):
        selected = processing.select_current_channel(channel("C.T. Red", [1, 2]), None, 200)
        self.assertIsNone(selected.channel)
        self.assertIn("NO_SHUNT_CHANNEL", selected.reason)

    def test_si_units_and_zero_threshold(self):
        amps = np.array([0.2]) * unit_factor_to_si("kA", "current")
        self.assertTrue(analysis.ct_is_usable(amps, 200.0))
        self.assertFalse(analysis.ct_is_usable(np.zeros(10), 0.0))

    def test_failed_ct_read_is_reported_and_shunt_is_used(self):
        ct = LoadedChannel(ChannelInfo(0, "C.T. Red", "A"), error="invalid samples")
        shunt = channel("Shunt Red", [1000])
        selected = processing.select_current_channel(ct, shunt, 200)
        self.assertIs(selected.channel, shunt)
        self.assertIn("CT_READ_ERROR:invalid samples", selected.reason)


class SettingsTests(unittest.TestCase):
    def test_all_detector_settings_round_trip_and_validate(self):
        configured = ProcessingSettings(200, minimum_event_ms=2, rms_window_ms=2.5,
            start_fraction_of_peak=0.05, end_fraction_of_peak=0.02,
            start_noise_multiplier=10, end_noise_multiplier=3,
            start_hold_ms=0.5, end_hold_ms=10, minimum_signal_to_noise=6)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            save_settings(configured, path)
            self.assertEqual(load_settings(path), configured)
            self.assertEqual(load_settings(path).detection_config(), configured.detection_config())
        invalid = [{"rms_window_ms": 0}, {"start_fraction_of_peak": 1.1},
            {"end_fraction_of_peak": 0}, {"end_fraction_of_peak": 0.1},
            {"end_noise_multiplier": 9}, {"start_noise_multiplier": -1},
            {"start_hold_ms": -1}, {"end_hold_ms": float("nan")},
            {"minimum_signal_to_noise": 0.5}, {"rms_window_ms": True}]
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                ProcessingSettings(200, **kwargs)

    def test_unset_and_saved_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "settings.json"
            self.assertIsNone(load_settings(path))
            save_settings(ProcessingSettings(123.5, minimum_event_ms=1.5), path)
            self.assertEqual(load_settings(path).ct_min_peak_a, 123.5)
            self.assertEqual(load_settings(path).minimum_event_ms, 1.5)
            save_settings(ProcessingSettings(200.0), path)
            self.assertEqual(load_settings(path).ct_min_peak_a, 200.0)

    def test_legacy_settings_keep_previous_minimum(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"ct_min_peak_a": 200}')
            self.assertEqual(load_settings(path), ProcessingSettings(200, minimum_event_ms=3.0))

    def test_invalid_minimum_duration(self):
        for value in (-1, float("nan"), float("inf"), "2", True, None):
            for cls in (ProcessingSettings, analysis.DetectionConfig):
                with self.subTest(value=value, cls=cls), self.assertRaises(ValueError):
                    if cls is ProcessingSettings:
                        cls(200, minimum_event_ms=value)
                    else:
                        cls(minimum_event_ms=value)

    def test_cli_overrides_preserve_other_settings_and_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test.dxd").touch()
            settings_path = root / "settings.json"
            save_settings(ProcessingSettings(200, minimum_event_ms=2.0), settings_path)
            reader = Mock()
            reader.load_recording.return_value = Mock()
            def run(*options):
                argv = ["process_dxd_folder", str(root), "--settings", str(settings_path), *options]
                with patch.object(sys, "argv", argv), patch.object(sys, "stdout", io.StringIO()), \
                        patch.object(processor, "DxdReader") as reader_class, \
                        patch.object(processor, "analyse_recording", return_value=[]) as process:
                    reader_class.return_value.__enter__.return_value = reader
                    processor.main()
                    return process.call_args.args[1]
            self.assertEqual(run("--ct-min-peak-a", "350"), ProcessingSettings(350, 2.0))
            self.assertEqual(run("--minimum-event-ms", "1"), ProcessingSettings(350, 1.0))
            self.assertEqual(load_settings(settings_path), ProcessingSettings(350, 1.0))
            self.assertEqual(run(), ProcessingSettings(350, 1.0))
            advanced = dict(rms_window_ms=2, start_fraction_of_peak=0.03, end_fraction_of_peak=0.01,
                start_noise_multiplier=10, end_noise_multiplier=5, start_hold_ms=0.5,
                end_hold_ms=12, minimum_signal_to_noise=6)
            flags = [part for key, value in advanced.items() for part in ("--" + key.replace("_", "-"), str(value))]
            expected = replace(ProcessingSettings(350, 1.0), **advanced)
            self.assertEqual(run(*flags), expected)
            self.assertEqual(run(), expected)
            self.assertEqual(run("--ct-min-peak-a", "400"), replace(expected, ct_min_peak_a=400))

    def test_invalid_settings_cannot_silently_change_selection(self):
        for value in [-1, float("nan"), float("inf"), "200", True]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ProcessingSettings(value)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"ct_min_peak_a": "invalid"}')
            with self.assertRaises(ValueError):
                load_settings(path)


class PipelineTests(unittest.TestCase):
    def make_recording(self):
        phases = []
        times = np.arange(2400) / FS
        for i, phase in enumerate(PHASES):
            start = 400 + i * 200
            current = np.zeros(2400)
            current[start:start + 400] = 1000
            ct = channel(f"C.T. {phase}", current, index=3*i, times=times)
            shunt = channel(f"Shunt {phase}", current * 2, index=3*i+1, times=times)
            voltage = channel(f"T.X. {phase}", np.arange(2400), index=3*i+2, times=times, unit="V")
            phases.append(PhaseChannels(phase, ct, shunt, voltage))
        return LoadedRecording(Path("test.dxd"), FS, 50.0, tuple(phases))

    def test_phases_have_independent_windows_and_pre_event_voltage(self):
        recording = self.make_recording()
        results = processing.analyse_recording(recording, ProcessingSettings(200))
        filtered = processing.analyse_recording(recording, ProcessingSettings(200, minimum_event_ms=25))
        for result in filtered:
            self.assertIsNone(result.event)
            self.assertEqual(result.settings.minimum_event_ms, 25)
            self.assertEqual(result.statuses, ["EVENT_SHORTER_THAN_MINIMUM"])
        for i, result in enumerate(results):
            start = 400 + i * 200
            self.assertEqual(result.event, (start, start + 400))
            self.assertAlmostEqual(result.metrics.start_time_s, start / FS)
            self.assertAlmostEqual(result.voltage_rms_v, np.sqrt(np.mean(np.arange(start, dtype=float) ** 2)))
            self.assertEqual(result.statuses, [])
            row = to_csv_row(result)
            for name, column in DETECTION_COLUMNS.items():
                self.assertEqual(row[column], getattr(ProcessingSettings(200), name))

    def test_reanalysis_reuses_inputs_and_has_independent_results(self):
        recording = self.make_recording()
        before = recording.phases[0].ct.signal.values.copy()
        with patch("builtins.open", side_effect=AssertionError("Analysis must not open files")), \
                patch.object(DxdReader, "load_recording", side_effect=AssertionError("Unexpected native read")):
            first = processing.analyse_recording(recording, ProcessingSettings(200))
            second = processing.analyse_recording(recording, ProcessingSettings(1500))
            repeated = processing.analyse_recording(recording, ProcessingSettings(200))
        self.assertEqual(first[0].current_source, "C.T.")
        self.assertEqual(second[0].current_source, "Shunt")
        self.assertIs(first[0].current.signal, recording.phases[0].ct.signal)
        self.assertIs(second[0].current.signal, recording.phases[0].shunt.signal)
        self.assertEqual([to_csv_row(r) for r in first], [to_csv_row(r) for r in repeated])
        first[0].statuses.append("REVIEW")
        self.assertNotIn("REVIEW", repeated[0].statuses)
        np.testing.assert_array_equal(recording.phases[0].ct.signal.values, before)
        with self.assertRaises(ValueError):
            recording.phases[0].ct.signal.values[0] = 0


class ReaderLifecycleTests(unittest.TestCase):
    def library(self):
        library = Mock()
        for name in ("DWICreateReader", "DWIDestroyReader", "DWIOpenDataFile",
                     "DWICloseDataFile", "DWGetLastStatus"):
            getattr(library, name).return_value = 0
        def measurement(handle, output):
            output._obj.sample_rate = FS
            return 0
        library.DWIGetMeasurementInfo.side_effect = measurement
        return library

    def test_file_and_reader_close_after_loading_failure(self):
        library = self.library()
        with self.assertRaisesRegex(ValueError, "broken metadata"):
            with DxdReader(library) as reader:
                with patch.object(reader, "_read_open_recording", side_effect=ValueError("broken metadata")):
                    reader.load_recording(Path("broken.dxd"))
        library.DWICloseDataFile.assert_called_once()
        library.DWIDestroyReader.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "with block"):
            reader.load_recording(Path("another.dxd"))

    def test_failed_open_does_not_close_unopened_file(self):
        library = self.library()
        library.DWIOpenDataFile.return_value = 2
        with self.assertRaises(RuntimeError):
            with DxdReader(library) as reader:
                reader.load_recording(Path("missing.dxd"))
        library.DWICloseDataFile.assert_not_called()
        library.DWIDestroyReader.assert_called_once()

    def test_loading_preserves_offsets_and_channel_failures(self):
        library = self.library()
        ct = ChannelInfo(0, "C.T. Red", "A")
        shunt = ChannelInfo(1, "Shunt Red", "A")
        voltage = ChannelInfo(2, "T.X. Red", "V")
        source_values = np.array([1., 2., 3.])
        def read(info, quantity):
            if info == ct:
                raise ValueError("unreadable CT")
            start = 10.0 if info == shunt else 9.99
            return Signal(source_values, start + np.arange(3) / FS)
        with DxdReader(library) as reader:
            with patch.object(reader, "_channel_list", return_value=[ct, shunt, voltage]), \
                    patch.object(reader, "_read_signal", side_effect=read) as reads:
                recording = reader.load_recording(Path("test.dxd"))
                self.assertEqual(reads.call_count, 3)
        library.DWICloseDataFile.assert_called_once()
        library.DWIDestroyReader.assert_called_once()
        self.assertEqual(recording.time_origin_s, 9.99)
        red = recording.phases[0]
        self.assertEqual(red.ct.error, "unreadable CT")
        self.assertIsNone(red.ct.signal)
        self.assertAlmostEqual(red.shunt.signal.timestamps[0], 0.01)
        self.assertEqual(red.voltage.signal.timestamps[0], 0.0)
        source_values[:] = 99
        np.testing.assert_array_equal(red.shunt.signal.values, [1, 2, 3])


@unittest.skipUnless(os.environ.get("DXD_TEST_DATA_DIR"), "Set DXD_TEST_DATA_DIR for native-reader checks")
class NativeReaderTests(unittest.TestCase):
    def test_attached_recordings(self):
        root = Path(os.environ["DXD_TEST_DATA_DIR"])
        for name, source in [("8361_Cal3_1.dxd", "Shunt"), ("8361_Test13_1.dxd", "C.T."),
                             ("8361_Test26_1.dxd", "Shunt"), ("8361_Test42_1.dxd", "Shunt")]:
            with self.subTest(file=name):
                matches = list(root.glob("*" + name))
                self.assertEqual(len(matches), 1)
                # All analyses below occur after load_recording closes the file and reader.
                recording = load_recording(matches[0])
                with patch.object(DxdReader, "load_recording", side_effect=AssertionError("Unexpected reload")):
                    rows = [to_csv_row(r) for r in processing.analyse_recording(recording, ProcessingSettings(200))]
                    self.assertEqual(len(rows), 3)
                    for row in rows:
                        self.assertEqual(row["Current Source"], source)
                        self.assertNotIn("ERROR", row["Status"])
                        if row["Duration (s)"] != "":
                            self.assertGreater(row["Duration (s)"], 0)
                            self.assertGreater(row["RMS Voltage (V)"], 0)
                            self.assertEqual(row["Voltage RMS End Time (s)"], row["Start Time (s)"])
                    if name == "8361_Test13_1.dxd":
                        blue = next(row for row in rows if row["Phase"] == "Blue")
                        self.assertEqual(blue["Status"], "EVENT_SHORTER_THAN_MINIMUM")
                        adjusted = processing.analyse_recording(recording, ProcessingSettings(200, minimum_event_ms=2))
                        blue = next(r for r in adjusted if r.phase == "Blue")
                        self.assertEqual(blue.statuses, [])
                        self.assertGreaterEqual(blue.metrics.duration_s, 0.002)
                        self.assertLess(blue.metrics.duration_s, 0.003)


if __name__ == "__main__":
    unittest.main()
