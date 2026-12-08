"""PySide6 single-file review screen. Run this file to launch the application."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Callable

from PySide6.QtCore import QThread, Qt, QSignalBlocker, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QComboBox, QDoubleSpinBox, QSplitter, QGroupBox, QScrollArea,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QFileDialog,
    QMessageBox, QProgressBar,
)

from dxd_reader import load_recording
from dxd_review import ReviewSession
from dxd_settings import ProcessingSettings, default_settings_path, load_settings, save_settings
from dxd_export import to_csv_row, write_csv
from review_settings import SettingsForm
from review_plots import WaveformPlots


class ReviewJob(QThread):
    """One serial background job; no QWidget or UI state is touched in run()."""
    def __init__(self, operation: Callable, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.value = None
        self.error = None

    def run(self):
        try:
            self.value = self.operation()
        except Exception as exc:
            self.error = str(exc)


class ReviewWindow(QMainWindow):
    def __init__(self, settings_path: Path | None = None):
        super().__init__()
        self.settings_path = settings_path or default_settings_path()
        self.session = None
        self.job = None
        self._job_success = None
        self._close_requested = False
        self._settings_pending = False
        self._window_pending = False
        self._manual_unexported = False
        self._displayed_phase = "Red"
        startup_error = None
        try:
            settings = load_settings(self.settings_path) or ProcessingSettings()
        except (ValueError, OSError) as exc:
            settings = ProcessingSettings()
            startup_error = str(exc)
        self.setWindowTitle("Dewesoft Reader — Single-file review")
        self.resize(1400, 920)
        self.setMinimumSize(1050, 720)
        self._active_settings = settings
        self._build_ui(settings)
        self._refresh_controls()
        if startup_error:
            QTimer.singleShot(0, lambda: self._show_error("Settings could not be loaded", startup_error))

    def _build_ui(self, settings):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        title = QLabel("DEWESOFT  /  RECORDING REVIEW")
        title.setStyleSheet("font-size: 20px; font-weight: 600; color: #163852; padding: 8px 0;")
        outer.addWidget(title)
        toolbar = QHBoxLayout()
        self.open_button = QPushButton("Open DXD…")
        self.open_button.clicked.connect(self._open_dialog)
        self.file_label = QLabel("Open a recording to inspect its waveforms and measurements.")
        self.file_label.setTextFormat(Qt.TextFormat.PlainText)
        self.export_button = QPushButton("Export all phases…")
        self.export_button.clicked.connect(self._export_dialog)
        toolbar.addWidget(self.open_button)
        toolbar.addWidget(self.file_label, 1)
        toolbar.addWidget(self.export_button)
        outer.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(splitter, 1)
        sidebar = QWidget()
        sidebar.setMinimumWidth(310)
        side = QVBoxLayout(sidebar)
        side.addWidget(QLabel("MEASUREMENT SETTINGS"))
        self.settings_form = SettingsForm(settings)
        self.settings_form.changed.connect(self._settings_edited)
        side.addWidget(self.settings_form)
        self.apply_settings_button = QPushButton("Save && apply settings\nResets manual windows")
        self.apply_settings_button.clicked.connect(self.apply_settings)
        side.addWidget(self.apply_settings_button)
        self.revert_settings_button = QPushButton("Revert unapplied settings")
        self.revert_settings_button.clicked.connect(self._revert_settings)
        side.addWidget(self.revert_settings_button)
        note = QLabel("Settings are shared across phases. Automatic results use the current detector. Manual windows bypass automatic duration filtering and are flagged in the export.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #556275; padding-top: 12px;")
        side.addWidget(note)
        side.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(sidebar)
        splitter.addWidget(scroll)

        review = QWidget()
        layout = QVBoxLayout(review)
        phase_bar = QHBoxLayout()
        phase_bar.addWidget(QLabel("Phase"))
        self.phase_combo = QComboBox()
        self.phase_combo.addItems(["Red", "White", "Blue"])
        self.phase_combo.currentTextChanged.connect(self._phase_changed)
        phase_bar.addWidget(self.phase_combo)
        self.mode_label = QLabel("No recording loaded")
        phase_bar.addWidget(self.mode_label, 1)
        self.fit_button = QPushButton("Fit plots")
        self.fit_button.clicked.connect(self.plots_fit)
        phase_bar.addWidget(self.fit_button)
        layout.addLayout(phase_bar)
        self.plots = WaveformPlots()
        self.plots.window_changed.connect(self._plot_window_changed)
        layout.addWidget(self.plots, 1)

        self.window_group = QGroupBox("Event window — drag the shaded current region or enter times")
        controls = QHBoxLayout(self.window_group)
        self.start_input, self.end_input = QDoubleSpinBox(), QDoubleSpinBox()
        for label, edit in (("Start", self.start_input), ("End (exclusive)", self.end_input)):
            controls.addWidget(QLabel(label))
            edit.setDecimals(6)
            edit.setSuffix(" ms")
            edit.setKeyboardTracking(False)
            edit.valueChanged.connect(self._numeric_window_changed)
            controls.addWidget(edit)
        self.use_window_button = QPushButton("Use selected window")
        self.use_window_button.clicked.connect(self.apply_window)
        self.reset_window_button = QPushButton("Restore automatic")
        self.reset_window_button.clicked.connect(self.reset_window)
        controls.addWidget(self.use_window_button)
        controls.addWidget(self.reset_window_button)
        layout.addWidget(self.window_group)
        self.detail_label = QLabel("")
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)
        splitter.addWidget(review)
        splitter.setSizes([330, 1000])
        splitter.setStretchFactor(1, 1)

        self.table = QTableWidget(3, 8)
        self.table.setHorizontalHeaderLabels(["Phase", "Source", "Duration (ms)", "Peak (kA)",
                                              "RMS (kA)", "I²t (10⁶ A²s)", "Pre-event V RMS", "Status"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setMaximumHeight(155)
        outer.addWidget(self.table)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(180)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().showMessage("Ready")

    def _show_error(self, title, message):
        QMessageBox.warning(self, title, message)

    def _confirm_discard(self):
        if not (self._manual_unexported or self._window_pending or self._settings_pending):
            return True
        return QMessageBox.question(self, "Discard pending review changes?",
            "There are unapplied settings, an unapplied window, or manual results not yet exported. Discard them?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Discard

    def _open_dialog(self):
        if not self._confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open recording", "", "Dewesoft recordings (*.dxd *.DXD)")
        if path:
            self.open_recording(Path(path))

    def open_recording(self, path: Path):
        if self.job is not None:
            return
        settings = self._active_settings
        self._start_job(lambda: ReviewSession(load_recording(path), settings), self._accept_session, "Loading recording…")

    def plots_fit(self):
        """Change the viewport without overwriting a pending event selection."""
        self.plots.current_plot.enableAutoRange()
        self.plots.voltage_plot.enableAutoRange(axis="y")

    def _start_job(self, operation, on_success, message):
        self.job = ReviewJob(operation, self)
        self._job_success = on_success
        self.job.finished.connect(self._finish_job)
        self.progress.show()
        self.statusBar().showMessage(message)
        self._refresh_controls()
        self.job.start()

    def _finish_job(self):
        job, callback = self.job, self._job_success
        self.job = None
        self._job_success = None
        self.progress.hide()
        try:
            if not self._close_requested:
                if job.error is not None:
                    self._show_error("Operation failed", job.error)
                    self.statusBar().showMessage("Operation failed; previous review retained.")
                else:
                    callback(job.value)
        finally:
            job.deleteLater()
            self._refresh_controls()
            if self._close_requested:
                self.close()

    def _accept_session(self, session):
        self.session = session
        self._active_settings = session.settings
        self.settings_form.set_settings(session.settings)
        self._settings_pending = self._window_pending = self._manual_unexported = False
        self.file_label.setText(f"{session.recording.path.name}  ·  {session.recording.base_rate_hz:,.0f} Hz")
        self.file_label.setToolTip(str(session.recording.path))
        self._render_phase()
        self._render_table()
        self.statusBar().showMessage("Loaded. Adjust settings or review the event window for each phase.")

    def _settings_edited(self):
        self._settings_pending = True
        self.statusBar().showMessage("Unapplied settings. Save & apply before exporting.")
        self._refresh_controls()

    def _revert_settings(self):
        self.settings_form.set_settings(self._active_settings)
        self._settings_pending = False
        self._refresh_controls()

    def apply_settings(self):
        if self.job is not None:
            return
        try:
            settings = self.settings_form.settings()
        except ValueError as exc:
            self._show_error("Invalid settings", str(exc))
            return
        def accept(session):
            try:
                save_settings(settings, self.settings_path)
            except OSError as exc:
                self._show_error("Cannot save settings", str(exc))
                return
            if session is not None:
                self._accept_session(session)
            else:
                self._active_settings = settings
                self._settings_pending = False
            self.statusBar().showMessage("Settings saved and applied. Manual windows reset.")
        if self.session:
            recording = self.session.recording
            self._start_job(lambda: ReviewSession(recording, settings), accept, "Reanalysing loaded samples…")
        else:
            accept(None)
            self._refresh_controls()

    def _phase_changed(self, phase):
        if self._window_pending:
            answer = QMessageBox.question(self, "Discard selected window?", "The selected window has not been applied. Discard it?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                with QSignalBlocker(self.phase_combo):
                    self.phase_combo.setCurrentText(self._displayed_phase)
                return
        self._displayed_phase = phase
        self._window_pending = False
        self._render_phase()
        self._refresh_controls()

    def _render_phase(self, reset_view=True):
        if not self.session:
            return
        result = self.session.result(self.phase_combo.currentText())
        bounds = self.plots.show_result(result, self.session.recording.base_rate_hz, reset_view)
        self.window_group.setEnabled(bounds is not None and self.job is None)
        if bounds:
            start, end = self.plots.event_region.getRegion()
            with QSignalBlocker(self.start_input), QSignalBlocker(self.end_input):
                for widget in (self.start_input, self.end_input):
                    widget.setRange(bounds[0] * 1000, bounds[1] * 1000)
                    widget.setSingleStep(1000 / (result.sample_rate_hz or self.session.recording.base_rate_hz))
                self.start_input.setValue(start * 1000)
                self.end_input.setValue(end * 1000)
        mode = "Manual window" if result.phase in self.session.overrides else "Automatic detection"
        if result.event is None:
            mode += " · no event; select a window to review manually"
        self.mode_label.setText(mode)
        current_name = result.current.info.name if result.current else "No usable current"
        voltage_name = result.voltage.info.name if result.voltage else "No voltage"
        self.detail_label.setText(f"{current_name} | {voltage_name}\nSelection: {result.selection_reason}\nStatus: {'; '.join(result.statuses) or 'OK'}")

    def _plot_window_changed(self, start, end):
        with QSignalBlocker(self.start_input), QSignalBlocker(self.end_input):
            self.start_input.setValue(start * 1000)
            self.end_input.setValue(end * 1000)
        self._mark_window_pending()

    def _numeric_window_changed(self):
        self.plots.set_window(self.start_input.value() / 1000, self.end_input.value() / 1000)
        self._mark_window_pending()

    def _mark_window_pending(self):
        self._window_pending = True
        self.statusBar().showMessage("Selected window is not applied. Use selected window to recalculate and export.")
        self._refresh_controls()

    def apply_window(self):
        if not self.session:
            return
        try:
            self.session.set_window(self.phase_combo.currentText(), self.start_input.value() / 1000,
                                    self.end_input.value() / 1000)
        except ValueError as exc:
            self._show_error("Invalid event window", str(exc))
            return
        self._window_pending = False
        self._manual_unexported = True
        self._render_phase(reset_view=False)
        self._render_table()
        self._refresh_controls()
        self.statusBar().showMessage("Manual window applied and snapped to sample edges. Export to save reviewed measurements.")

    def reset_window(self):
        if self.session:
            self.session.reset_window(self.phase_combo.currentText())
            self._window_pending = False
            self._manual_unexported = True
            self._render_phase(reset_view=False)
            self._render_table()
            self._refresh_controls()

    def _render_table(self):
        for row, result in enumerate(self.session.results()):
            metrics = result.metrics
            values = [result.phase, result.current_source,
                      metrics.duration_s * 1000 if metrics else None,
                      metrics.peak_current_a / 1000 if metrics else None,
                      metrics.rms_current_a / 1000 if metrics else None,
                      metrics.i2t_a2s / 1e6 if metrics else None, result.voltage_rms_v,
                      "; ".join(result.statuses) or "OK"]
            for column, value in enumerate(values):
                text = "—" if value is None else (f"{value:.6g}" if isinstance(value, float) else str(value))
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(row, column, item)

    def _export_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export reviewed measurements",
            str(self.session.recording.path.with_name(self.session.recording.path.stem + "_review.csv")), "CSV (*.csv)")
        if path:
            try:
                self.export_results(Path(path))
            except (ValueError, OSError) as exc:
                self._show_error("Export failed", str(exc))

    def export_results(self, path: Path):
        if not self.session or self.job or self._settings_pending or self._window_pending:
            raise ValueError("Apply or revert pending changes before exporting.")
        if path.suffix.lower() != ".csv":
            raise ValueError("Choose a .csv filename.")
        write_csv([to_csv_row(r) for r in self.session.results()], path)
        self._manual_unexported = False
        self.statusBar().showMessage(f"Exported all three phases to {path}")

    def _refresh_controls(self):
        busy = self.job is not None
        ready = self.session is not None and not busy
        self.open_button.setEnabled(not busy)
        self.settings_form.setEnabled(not busy)
        self.apply_settings_button.setEnabled(not busy)
        self.revert_settings_button.setEnabled(not busy and self._settings_pending)
        self.phase_combo.setEnabled(ready)
        self.fit_button.setEnabled(ready)
        self.plots.setEnabled(ready)
        self.export_button.setEnabled(ready and not self._settings_pending and not self._window_pending)
        self.window_group.setEnabled(ready and self.plots.event_region.isVisible())
        self.use_window_button.setEnabled(ready and self._window_pending and not self._settings_pending)
        self.reset_window_button.setEnabled(ready)

    def closeEvent(self, event):
        if self.job is not None:
            if self._confirm_discard():
                self._close_requested = True
                self.statusBar().showMessage("Closing when the current operation finishes…")
            event.ignore()
        elif self._close_requested or self._confirm_discard():
            event.accept()
        else:
            event.ignore()


def main():
    parser = argparse.ArgumentParser(description="Review one DXD recording in a desktop window")
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("--settings", type=Path, default=default_settings_path())
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    window = ReviewWindow(args.settings)
    window.show()
    if args.file:
        QTimer.singleShot(0, lambda: window.open_recording(args.file))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
