# Dewesoft Reader

Batch analysis and a PySide6 desktop review screen for Dewesoft DXD recordings.
The GUI runs from Python; a packaged Windows executable is a later milestone.

## Single-file desktop review

Use 64-bit Python 3.10 or later. From the repository root:

```powershell
python -m pip install -r requirements-gui.txt
python DWDataReader/examples/Python/review_app.py
```

An optional DXD path opens a recording on startup. `--settings PATH` selects an
alternative settings file; otherwise the GUI shares the CLI settings file.
The GUI uses saved settings, or the current backend defaults (including a 10 A
CT threshold) when no settings file exists. Review and save these values for
your test circuit before relying on results.

1. Open a DXD recording. Loading and automatic analysis run in a background
   thread. The reader closes before the loaded recording reaches the screen.
2. Select Red, White or Blue to view aligned current and voltage plots. Pan
   and zoom with the plot controls; **Fit plots** restores the full view.
3. Drag the shaded current region or enter start/end times in milliseconds,
   then click **Use selected window**. Boundaries snap to sample edges; the end
   is exclusive. Each phase retains its own override. **Restore automatic**
   discards that phase's override.
4. Review duration, peak current, current RMS, I²t and pre-event voltage RMS in
   the three-phase table. Voltage RMS is recomputed from the beginning of the
   voltage signal to the selected event start. Its interval is shaded green.
5. Edit measurement settings and choose **Save & apply settings** to validate,
   save and reanalyse the samples already in memory. This resets all manual
   windows, since changed settings can select a different current source.
6. Export all three phases to CSV. Pending settings or window edits must first
   be applied or reverted. Manual measurements carry `MANUAL_EVENT_WINDOW`
   in the Status column and use the existing CSV schema.

Manual windows bypass automatic duration filtering, allowing review of an event
rejected by the detector. Automatic detection behaviour is unchanged. Existing
warnings and source-selection reasons remain visible. Opening another recording
or closing prompts before discarding pending edits or unexported manual results.
Manual windows are retained only in the current session; the CSV saves their
measurements but cannot restore an editable review session.

### GUI code organisation

- `dxd_review.py`: GUI-independent review state and manual-window measurements.
- `review_settings.py`: editable settings form; backend validation remains shared.
- `review_plots.py`: linked waveforms and event-region interaction.
- `review_app.py`: window composition, background jobs, edit state and export.

Loading, automatic analysis and CSV output remain in their existing modules.
Only one background job runs at a time. Closing during a job waits for completion
so the native reader is not destroyed midway through a read.

### Validation and remaining platform work

Run `python -m unittest discover -s tests -v`. GUI tests run when GUI dependencies
are installed and use Qt's offscreen platform. Set `DXD_TEST_DATA_DIR` to the
sample folder to include native-reader and GUI-load checks. Current validation
was performed on Linux with PySide6 6.12.1 and PyQtGraph 0.14.0, including the
provided recordings. Windows display scaling, DLL loading and executable
packaging still need validation on Windows.

## Run on Windows

Use 64-bit Python 3.10 or later with the supplied 64-bit reader DLL. From the
repository root in PowerShell:

```powershell
python -m pip install -r requirements.txt
$ctThresholdAmps = Read-Host "CT minimum peak current (amps)"
python DWDataReader/examples/Python/process_dxd_folder.py "D:\Measurements" --ct-min-peak-a $ctThresholdAmps -o "D:\Measurements\summary.csv"
```

Choose the threshold for your measurements. No default threshold is assumed.
The setting is shared by all three phases and saved in
`%APPDATA%\DewesoftReader\settings.json`. Subsequent runs can omit
`--ct-min-peak-a`. Pass it again to change the saved setting. `--settings PATH`
selects an alternative settings file, and `--recursive` includes subfolders.
Invalid settings produce an error instead of silently selecting a different
current source. A missing, negative or non-finite threshold is rejected; zero
is permitted, but an exactly zero CT signal is still rejected.

Minimum event duration is also a saved setting, shared across phases. Use
`--minimum-event-ms VALUE` to change it; for example, `--minimum-event-ms 2`
sets a 2 ms minimum. Omit the flag on later runs to reuse the saved value.
Changing either setting preserves the other. Existing settings files that
contain only the CT threshold retain the previous 3 ms minimum.

The duration must be finite and non-negative. A value of `0` disables only the
minimum-duration filter; the detector's other signal and hold-time criteria
still apply. The value is available through `ProcessingSettings` in the
GUI settings panel, and each CSV row records `Minimum Event Duration (ms)`.

All event-detection controls below are saved in the same settings file and
shared across phases. Omitted options retain their saved values. Older settings
files receive the defaults below for missing fields. Changing one option does
not reset any others. All values must be finite numbers.

| Command-line option | Default | Allowed values / meaning |
| --- | --- | --- |
| `--rms-window-ms` | 1 | Greater than 0; RMS envelope window in milliseconds |
| `--start-fraction-of-peak` | 0.01 | Greater than 0 and at most 1; 0.01 means 1% |
| `--end-fraction-of-peak` | 0.005 | Greater than 0 and no greater than the start fraction |
| `--start-noise-multiplier` | 8 | Non-negative multiple of the estimated noise floor |
| `--end-noise-multiplier` | 4 | Non-negative and no greater than the start multiplier |
| `--start-hold-ms` | 0.25 | Non-negative; sustained time above the start threshold |
| `--end-hold-ms` | 15 | Non-negative; sustained time below the end threshold |
| `--minimum-event-ms` | 3 | Non-negative; 0 disables the minimum-duration filter |
| `--minimum-signal-to-noise` | 5 | At least 1; minimum envelope peak/noise ratio |

The start/end thresholds are calculated as the greater of the noise-floor
multiple and `noise + fraction × (envelope peak − noise)`. Fractions apply to
the envelope's range above the noise floor. Setting a hold time to 0 removes
the extra hold requirement but still requires at least one qualifying sample.
The RMS window and hold times are rounded to the nearest sample (at least one);
minimum event duration rounds up. Every CSV row records all detector settings,
including rows flagged for review. These preferences are available to the
GUI through `ProcessingSettings.detection_config()`.

## Measurement rules

- For each phase, prefer the CT if its maximum absolute scaled current over the
  recording is at least the threshold in **amps**. Otherwise use the shunt.
  A missing/unreadable CT also permits fallback, with the reason recorded.
- A qualifying CT is retained even if event detection subsequently fails.
  This rule does not attempt to identify CT saturation, clipping or spikes.
- Each phase has its own event window based on its selected current channel.
  The existing RMS envelope and hold times locate candidate events; raw
  current threshold crossings refine the start and exclusive end indices.
  Metrics use original scaled samples, not the smoothed envelope.
- The saved minimum event duration controls which detected events qualify.
  Durations shorter than that minimum are flagged; a minimum between sample
  boundaries rounds up to the next sample, allowing for timestamp round-off.
- Current RMS, peak, duration and I²t are calculated within that event window.
- Voltage RMS uses all available voltage samples from the beginning of the
  voltage signal up to, but excluding, that phase's current-event start.
  If there are no pre-event samples, voltage RMS is blank and the row is flagged.
- Calibration files produce measurements using the same rules; they do not
  generate or apply calibration correction factors.

Native timestamps retain channel offsets. Exported times are relative to the
earliest successfully read candidate current/voltage sample in that recording.
Current detection uses the channel's observed sample interval rather than
assuming the file's base sample rate applies to every channel. Nonuniform
current timestamps are flagged for review rather than silently analysed as
uniform. The metric helpers support time-weighted RMS and I²t for irregular
timestamps, but automatic event detection still requires uniform current data.

CSV results include the threshold, measured CT peak, current source, selection
reason, event start/end and voltage RMS interval. `RMS Voltage (V)` now means
**pre-event** RMS; it is not directly comparable to older exports that used
voltage during the current event. Existing result CSVs are historical outputs,
not verified reference measurements, and are left unchanged.

## Structure

The backend has three explicit operations: **load a recording**, **analyse loaded
samples**, and **export results**. Loading takes no measurement settings.
Reanalysis takes no file handles and makes no native-library calls.

| Module | Responsibility |
| --- | --- |
| `dxd_recording.py` | Plain recording, channel and signal data types. Signals own read-only SI arrays and aligned relative timestamps. |
| `dxd_reader.py` | `DxdReader` owns native resources. `load_recording(path)` returns data after closing the file and reader. |
| `dxd_processing.py` | `analyse_recording(recording, settings)` returns typed per-phase results, including selected channels, event indices, metrics and statuses. |
| `dxd_analysis.py` | Existing detection and numerical metric functions, unchanged by the loading/analysis refactor. |
| `dxd_export.py` | Converts typed results into the existing CSV column order, units and blank-value conventions. |
| `dxd_settings.py` | Validates and persists user preferences. |
| `process_dxd_folder.py` | Thin CLI: settings, folder discovery, load/analyse/export and batch error reporting. |

These files are under `DWDataReader/examples/Python/` alongside the vendor
reader module and native libraries. From that import path, a review screen can
load once and reanalyse with different settings:

```python
from dataclasses import replace
from dxd_reader import load_recording
from dxd_processing import analyse_recording

recording = load_recording(path)
results = analyse_recording(recording, settings)
updated = analyse_recording(recording, replace(settings, ct_min_peak_a=threshold_a))
```

`path`, `settings` and `threshold_a` above are inputs supplied by the caller.
Both analyses use the same arrays. Results are independent, and analysis does
not modify the loaded recording. `PhaseAnalysis.metrics` contains SI numbers
or is `None` when no measurements are available; `statuses` is a list, not a
CSV-formatted string. `to_csv_row(result)` performs presentation formatting.

A loaded recording retains the selected **CT, shunt and voltage candidates**
for each phase, including their metadata and any read errors. Both current
sources are retained so changing the CT threshold never requires rereading the
file. It does not eagerly load unrelated channels. Name matching, duplicate
selection rules and the common time-origin calculation remain unchanged.

For a batch, `with DxdReader() as reader:` reuses one native reader across
`reader.load_recording(path)` calls. Each file closes before its loaded data is
returned. The recording remains valid after the reader context exits. A reader
is sequential and should not be shared across threads. There is no module-level
native-library state in the new loading/analysis interface.

The CLI options and CSV format remain compatible. The former internal
`process_file(reader, path, settings)` and `analyse_open_file(...)` functions
are replaced by these explicit interfaces; callers importing the old helpers
should migrate. The independent quick-export and CSV graphing utilities are
unchanged.

The refactor was compared against its parent implementation on all four
provided recordings with three settings configurations: 200 A / 3 ms,
200 A / 2 ms, and a high CT threshold forcing shunt fallback. All 36 exported
phase rows matched exactly. This confirms refactoring equivalence for those
cases; it is not independent validation of detection accuracy. The previously
identified detection edge cases are intentionally deferred.

## Verification

```powershell
python -m unittest discover -s tests -v
```

The optional integration check needs the four supplied recordings:
`8361_Cal3_1.dxd`, `8361_Test13_1.dxd`, `8361_Test26_1.dxd` and
`8361_Test42_1.dxd` (upload filename prefixes are accepted).

```powershell
$env:DXD_TEST_DATA_DIR = "D:\SampleRecordings"
python -m unittest discover -s tests -v
```

The tests use **200 A only as a test fixture**, not an application default or a
recommended operating threshold. Checks cover threshold equality and fallback,
settings persistence, independent phase windows, pre-event voltage selection,
irregular time weights, and a known 40 ms/1,000 A rectangular pulse with an
expected I²t of 40,000 A²s.

The native integration checks ran on Linux with the bundled library; Windows
DLL execution and future executable packaging still need Windows validation.
The supplied files are smoke-test inputs, not independently verified numerical
references. Test13 blue is flagged `EVENT_SHORTER_THAN_MINIMUM` at the default
3 ms minimum; the integration test confirms it is included when the saved
minimum is changed to 2 ms. These values demonstrate the setting's effect,
not a recommendation for the appropriate measurement rule.

## Next desktop milestone

Add a single-file review screen with channel selection, current/voltage plots,
editable event boundaries, a measurement-settings panel, recalculation and
CSV export. Validate representative results against independently checked
measurements before packaging the Windows executable.
