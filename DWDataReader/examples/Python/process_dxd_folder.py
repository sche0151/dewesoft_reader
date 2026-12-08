"""Command-line batch runner: load, analyse, then export each DXD recording."""
from __future__ import annotations

import argparse
from dataclasses import fields, replace
from pathlib import Path

from dxd_analysis import DetectionConfig
from dxd_settings import ProcessingSettings, default_settings_path, load_settings, save_settings
from dxd_reader import DxdReader
from dxd_processing import analyse_recording
from dxd_export import DETECTION_COLUMNS, file_error_rows, to_csv_row, write_csv


def find_dxd_files(folder: Path, recursive: bool) -> list[Path]:
    iterator = folder.rglob("*") if recursive else folder.iterdir()
    return sorted(path for path in iterator if path.is_file() and path.suffix.lower() == ".dxd")


def main():
    parser = argparse.ArgumentParser(
        description="Batch-process Dewesoft .dxd files into one phase-per-row summary CSV."
    )
    parser.add_argument("folder", type=Path, help="Folder containing .dxd files")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output CSV path (default: <folder>/dxd_summary.csv)",
    )
    parser.add_argument("--recursive", action="store_true", help="Also search subfolders")
    parser.add_argument("--ct-min-peak-a", type=float, help="Shared CT peak threshold in amps; saved for future runs")
    for field in fields(DetectionConfig):
        note = "; 0 disables duration filtering" if field.name == "minimum_event_ms" else ""
        parser.add_argument("--" + field.name.replace("_", "-"), type=float,
                            help=f"{DETECTION_COLUMNS[field.name]}; saved for future runs (default: {field.default}{note})")
    parser.add_argument("--settings", type=Path, default=default_settings_path(), help="Settings JSON path")
    args = parser.parse_args()
    try:
        settings = load_settings(args.settings)
        if settings is None and args.ct_min_peak_a is not None:
            settings = ProcessingSettings(args.ct_min_peak_a)
        if settings is not None:
            overrides = {field.name: getattr(args, field.name) for field in fields(ProcessingSettings)
                         if getattr(args, field.name) is not None}
            settings = replace(settings, **overrides)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if settings is None:
        parser.error("No CT threshold configured. Supply --ct-min-peak-a AMPS on the first run.")

    folder = args.folder.resolve()
    if not folder.is_dir():
        raise SystemExit(f"Not a folder: {folder}")

    output_path = args.output.resolve() if args.output else folder / "dxd_summary.csv"
    files = find_dxd_files(folder, args.recursive)
    if not files:
        raise SystemExit(f"No .dxd files found in {folder}")

    if overrides:
        try:
            save_settings(settings, args.settings)
        except OSError as exc:
            parser.error(f"Cannot save settings: {exc}")
    print(f"CT minimum peak: {settings.ct_min_peak_a:g} A (settings: {args.settings})")
    print(f"Minimum event duration: {settings.minimum_event_ms:g} ms")
    rows = []
    with DxdReader() as reader:
        for number, path in enumerate(files, start=1):
            print(f"[{number}/{len(files)}] {path.name}")
            try:
                recording = reader.load_recording(path)
                results = analyse_recording(recording, settings)
                rows.extend(to_csv_row(result) for result in results)
            except Exception as exc:
                rows.extend(file_error_rows(path.name, settings, exc))

    write_csv(rows, output_path)
    print(f"Wrote {len(rows)} rows to: {output_path}")


if __name__ == "__main__":
    main()
