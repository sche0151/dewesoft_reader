"""Plot the temperature trend peak for every test in the datalogger summary."""
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(r"C:/Users/shang/Desktop/Ausnet - P02616733 - 252108466")


def plot_trend_peak(root: Path) -> None:
    test, channel, peak = "Test number", "Channel", "Trend peak (°C)"
    df = pd.read_csv(root / "datalogger_summary.csv", usecols=[test, channel, peak])
    for column in (test, peak):
        df[column] = pd.to_numeric(df[column], errors="coerce")

    df = df.loc[np.isfinite(df[test]) & df[channel].notna()]
    tests = sorted(df[test].unique())
    readings = df.loc[np.isfinite(df[peak])]
    if readings.empty:
        raise ValueError("No valid trend peak measurements to plot.")

    groups = readings.groupby(channel, sort=True)
    colours = plt.get_cmap("tab10" if len(groups) <= 10 else "turbo", len(groups))
    fig, ax = plt.subplots(figsize=(12, 6), layout="constrained")
    channel_width = 0.8 / len(groups)
    for index, (name, data) in enumerate(groups):
        centre = (index - (len(groups) - 1) / 2) * channel_width
        positions = data[test].astype(float) + centre
        for _, repeats in data.groupby(test):
            count = len(repeats)
            offsets = (np.arange(count) - (count - 1) / 2) * channel_width / count
            positions.loc[repeats.index] += offsets

        temperatures = data[peak]
        colour = colours(index)
        ax.vlines(positions, 0, temperatures, color=colour, linewidth=1.5)
        ax.scatter(positions, temperatures, color=colour, label=name, s=32, zorder=3)

    ax.axhline(0, color="grey", linewidth=0.8)
    ax.set(title="Temperature trend peak by test", xlabel=test, ylabel=peak, xticks=tests)
    ax.tick_params(axis="x", labelrotation=45 if len(tests) > 20 else 0)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_axisbelow(True)
    ax.legend(title="Temperature channel", loc="upper left", bbox_to_anchor=(1.01, 1))
    output = root / "trend_peak_by_test.png"
    fig.savefig(output, dpi=150)
    plt.close(fig)
    print(f"Saved {output}")


if __name__ == "__main__":
    plot_trend_peak(PROJECT_ROOT)
