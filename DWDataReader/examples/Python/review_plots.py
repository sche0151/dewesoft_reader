"""Linked current/voltage plots and a draggable current-event region."""
from PySide6.QtCore import Signal, QSignalBlocker
from PySide6.QtWidgets import QWidget, QVBoxLayout
import pyqtgraph as pg

from dxd_review import sample_edges

PHASE_COLOURS = {"Red": "#c84646", "White": "#556275", "Blue": "#2563c0"}


class WaveformPlots(QWidget):
    window_changed = Signal(float, float)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.current_plot = pg.PlotWidget(background="w")
        self.voltage_plot = pg.PlotWidget(background="w")
        for plot in (self.current_plot, self.voltage_plot):
            plot.showGrid(x=True, y=True, alpha=0.15)
            plot.setLabel("bottom", "Time", units="s")
            plot.getAxis("left").setWidth(75)
            layout.addWidget(plot)
        self.current_plot.setLabel("left", "Current", units="A")
        self.voltage_plot.setLabel("left", "Voltage", units="V")
        self.voltage_plot.setXLink(self.current_plot)
        self.current_curve = self.current_plot.plot(pen=pg.mkPen("#2563c0", width=1.4))
        self.voltage_curve = self.voltage_plot.plot(pen=pg.mkPen("#258571", width=1.4))
        self.event_region = pg.LinearRegionItem(brush=(43, 110, 180, 30), swapMode="block")
        self.pre_voltage = pg.LinearRegionItem(brush=(37, 133, 113, 25), movable=False)
        self.current_plot.addItem(self.event_region)
        self.voltage_plot.addItem(self.pre_voltage)
        self.event_region.hide()
        self.pre_voltage.hide()
        self.event_region.sigRegionChangeFinished.connect(self._changed)

    def _changed(self):
        self.window_changed.emit(*self.event_region.getRegion())

    def set_window(self, start, end):
        with QSignalBlocker(self.event_region):
            self.event_region.setRegion((start, end))

    def show_result(self, result, base_rate_hz, reset_view=True):
        current = result.current.signal if result.current else None
        voltage = result.voltage.signal if result.voltage else None
        self.current_curve.setPen(pg.mkPen(PHASE_COLOURS[result.phase], width=1.4))
        self.current_curve.setData(current.timestamps, current.values) if current else self.current_curve.setData([], [])
        self.voltage_curve.setData(voltage.timestamps, voltage.values) if voltage else self.voltage_curve.setData([], [])
        self.current_plot.setTitle(f"{result.phase} current · {result.current_source or 'unavailable'}")
        self.voltage_plot.setTitle("Voltage · shaded interval used for pre-event RMS")
        bounds = None
        try:
            edges = sample_edges(result, base_rate_hz)
            bounds = (float(edges[0]), float(edges[-1]))
        except ValueError:
            pass
        with QSignalBlocker(self.event_region):
            self.event_region.setVisible(bounds is not None)
            if bounds is not None:
                self.event_region.setBounds(bounds)
                region = (result.metrics.start_time_s, result.metrics.end_time_s) if result.metrics else bounds
                self.event_region.setRegion(region)
        self.pre_voltage.setVisible(result.voltage_rms_v is not None)
        if result.voltage_rms_v is not None:
            self.pre_voltage.setRegion((result.voltage_rms_start_s, result.voltage_rms_end_s))
        if reset_view:
            self.current_plot.enableAutoRange()
            self.voltage_plot.enableAutoRange(axis="y")
        return bounds
