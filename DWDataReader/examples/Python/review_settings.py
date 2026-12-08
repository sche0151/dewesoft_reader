"""Measurement settings form. Validation remains in ProcessingSettings."""
from dataclasses import asdict
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QFormLayout, QLineEdit
from dxd_settings import ProcessingSettings

FIELDS = (
    ("ct_min_peak_a", "CT minimum peak (A)", "Use shunt when CT peak is below this value."),
    ("rms_window_ms", "RMS window (ms)", "Positive smoothing window for detection only."),
    ("start_fraction_of_peak", "Start peak fraction", "0.01 = 1%; greater than 0 and at most 1."),
    ("end_fraction_of_peak", "End peak fraction", "Greater than 0; no larger than start fraction."),
    ("start_noise_multiplier", "Start noise multiplier", "Non-negative multiple of estimated noise."),
    ("end_noise_multiplier", "End noise multiplier", "Non-negative; no larger than start multiplier."),
    ("start_hold_ms", "Start hold (ms)", "Non-negative time above start threshold."),
    ("end_hold_ms", "End hold (ms)", "Non-negative time below end threshold."),
    ("minimum_event_ms", "Minimum event (ms)", "0 disables the automatic minimum-duration filter."),
    ("minimum_signal_to_noise", "Minimum signal/noise", "At least 1."),
)


class SettingsForm(QWidget):
    changed = Signal()

    def __init__(self, settings: ProcessingSettings):
        super().__init__()
        layout = QFormLayout(self)
        self.editors = {}
        for name, label, description in FIELDS:
            edit = QLineEdit()
            edit.setToolTip(description)
            edit.setAccessibleName(label)
            edit.textEdited.connect(self.changed)
            self.editors[name] = edit
            layout.addRow(label, edit)
        self.set_settings(settings)

    def set_settings(self, settings: ProcessingSettings):
        for name, value in asdict(settings).items():
            self.editors[name].setText(str(value))

    def settings(self) -> ProcessingSettings:
        values = {}
        for name, label, _ in FIELDS:
            try:
                values[name] = float(self.editors[name].text())
            except ValueError as exc:
                raise ValueError(f"{label} must be a number.") from exc
        return ProcessingSettings(**values)
