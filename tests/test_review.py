"""Review calculations and optional offscreen Qt interaction checks."""
import csv
import os
from pathlib import Path
import sys
import tempfile
import time
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'DWDataReader/examples/Python'))
from dxd_recording import ChannelInfo, LoadedChannel, LoadedRecording, PhaseChannels, Signal
from dxd_review import ReviewSession
from dxd_settings import ProcessingSettings, load_settings


def recording():
    times = np.arange(2400) / 20000
    current = np.zeros(2400)
    current[400:800] = 1000
    phases = []
    for phase in ('Red', 'White', 'Blue'):
        ct = LoadedChannel(ChannelInfo(0, f'C.T. {phase}', 'A'), Signal(current, times))
        voltage = LoadedChannel(ChannelInfo(1, f'T.X. {phase}', 'V'), Signal(np.arange(2400), times))
        phases.append(PhaseChannels(phase, ct=ct, voltage=voltage))
    return LoadedRecording(Path('test.dxd'), 20000, 0, tuple(phases))


class ReviewTests(unittest.TestCase):
    def test_manual_measurements_snap_and_leave_other_phases_unchanged(self):
        session = ReviewSession(recording(), ProcessingSettings())
        blue = session.result('Blue')
        session.set_window('Red', .025001, .035001)
        red = session.result('Red')
        self.assertEqual(red.event, (500, 700))
        self.assertAlmostEqual(red.metrics.duration_s, .01)
        self.assertAlmostEqual(red.metrics.rms_current_a, 1000)
        self.assertAlmostEqual(red.metrics.i2t_a2s, 10000)
        self.assertAlmostEqual(red.voltage_rms_v, np.sqrt(np.mean(np.arange(500, dtype=float) ** 2)))
        self.assertIn('MANUAL_EVENT_WINDOW', red.statuses)
        self.assertIs(session.result('Blue'), blue)
        self.assertNotIn('MANUAL_EVENT_WINDOW', session.automatic['Red'].statuses)
        session.reset_window('Red')
        self.assertIs(session.result('Red'), session.automatic['Red'])

    def test_manual_recovery_and_invalid_windows(self):
        session = ReviewSession(recording(), ProcessingSettings(minimum_event_ms=25))
        self.assertIsNone(session.result('Red').event)
        session.set_window('Red', .02, .021)
        self.assertEqual(session.result('Red').statuses, ['MANUAL_EVENT_WINDOW'])
        previous = session.result('Red')
        for start, end in [(0.03, .02), (-1, .03), (.02, 1), (.02, .020001), (float('nan'), .03)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                session.set_window('Red', start, end)
            self.assertIs(session.result('Red'), previous)
        session.set_window('Red', 0, .12)
        self.assertIn('NO_PRE_EVENT_VOLTAGE', session.result('Red').statuses)
        self.assertIn('EVENT_END_AT_RECORD_BOUNDARY', session.result('Red').statuses)


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from review_app import ReviewWindow
    GUI_AVAILABLE = True
except ImportError:
    GUI_AVAILABLE = False


@unittest.skipUnless(GUI_AVAILABLE, 'Install requirements-gui.txt for Qt checks')
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = ReviewWindow(Path(self.temp.name) / 'settings.json')
        self.errors = []
        self.window._show_error = lambda title, message: self.errors.append((title, message))
        self.window._confirm_discard = lambda: True
        self.window.show()
        self.window._accept_session(ReviewSession(recording(), ProcessingSettings()))
        self.window._refresh_controls()
        self.app.processEvents()

    def tearDown(self):
        self.wait_job()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def wait_job(self):
        deadline = time.monotonic() + 20
        while self.window.job is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertIsNone(self.window.job, 'Worker did not finish')

    def test_window_edits_fit_phase_switch_and_export(self):
        w = self.window
        w.start_input.setValue(25)
        w.end_input.setValue(35)
        self.assertFalse(w.export_button.isEnabled())
        w.fit_button.click()
        self.assertAlmostEqual(w.plots.event_region.getRegion()[0], .025)
        with self.assertRaises(ValueError):
            w.export_results(Path(self.temp.name) / 'stale.csv')
        w.use_window_button.click()
        self.assertEqual(w.session.result('Red').event, (500, 700))
        w.phase_combo.setCurrentText('Blue')
        self.assertEqual(w.session.result('Blue').event, (400, 800))
        destination = Path(self.temp.name) / 'review.csv'
        w.export_results(destination)
        with destination.open(newline='', encoding='utf-8-sig') as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 3)
        self.assertIn('MANUAL_EVENT_WINDOW', rows[0]['Status'])
        self.assertNotIn('MANUAL_EVENT_WINDOW', rows[2]['Status'])
        self.assertFalse(w._manual_unexported)

    def test_settings_reanalyse_without_loading_and_reset_manual(self):
        w = self.window
        w.session.set_window('Red', .025, .035)
        editor = w.settings_form.editors['minimum_event_ms']
        editor.setText('25')
        editor.textEdited.emit('25')
        self.assertFalse(w.export_button.isEnabled())
        with patch('review_app.load_recording', side_effect=AssertionError('Unexpected load')):
            w.apply_settings_button.click()
            self.wait_job()
        self.assertEqual(self.errors, [])
        self.assertEqual(w.session.overrides, {})
        self.assertIsNone(w.session.result('Red').event)
        self.assertEqual(load_settings(w.settings_path).minimum_event_ms, 25)
        editor.setText('-1')
        editor.textEdited.emit('-1')
        w.apply_settings_button.click()
        self.assertTrue(self.errors)
        self.assertEqual(load_settings(w.settings_path).minimum_event_ms, 25)

    def test_failed_load_retains_review_and_success_discards_pending_settings(self):
        w = self.window
        previous = w.session
        w.settings_form.editors['ct_min_peak_a'].setText('9999')
        w._settings_edited()
        with patch('review_app.load_recording', side_effect=ValueError('bad file')):
            w.open_recording(Path('bad.dxd'))
            self.wait_job()
        self.assertIs(w.session, previous)
        self.assertTrue(w._settings_pending)
        with patch('review_app.load_recording', return_value=recording()):
            w.open_recording(Path('good.dxd'))
            self.wait_job()
        self.assertEqual(w.session.settings.ct_min_peak_a, 10)
        self.assertFalse(w._settings_pending)

    def test_close_waits_for_worker_without_accepting_result(self):
        release = Event()
        accepted = []
        self.window._start_job(lambda: release.wait(10), accepted.append, 'Working')
        try:
            self.window.close()
            self.assertTrue(self.window._close_requested)
            self.assertTrue(self.window.isVisible())
        finally:
            release.set()
        self.wait_job()
        self.assertFalse(self.window.isVisible())
        self.assertEqual(accepted, [])

    @unittest.skipUnless(os.environ.get('DXD_TEST_DATA_DIR'), 'Set DXD_TEST_DATA_DIR for native GUI load')
    def test_native_worker_load_and_export(self):
        source = next(Path(os.environ['DXD_TEST_DATA_DIR']).glob('*8361_Test13_1.dxd'))
        self.window.open_recording(source)
        self.wait_job()
        self.assertEqual(self.errors, [])
        self.assertEqual(self.window.session.recording.path, source)
        self.window.export_results(Path(self.temp.name) / 'native.csv')


if __name__ == '__main__':
    unittest.main()
