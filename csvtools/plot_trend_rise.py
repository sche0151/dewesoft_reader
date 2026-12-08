"""Plot temperature trend rise for every test in the datalogger summary."""
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(r"C:/Users/shang/Desktop/Ausnet - P02616733 - 252108466")


def plot_trend_rise(root: Path) -> None:
    test, channel, rise = "Test number", "Channel", "Trend rise (K)"
    df = pd.read_csv(root / "datalogger_summary.csv", usecols=[test, channel, rise])
    for column in (test, rise):
        df[column] = pd.to_numeric(df[column], errors="coerce")

    df = df.loc[np.isfinite(df[test]) & df[channel].notna()]
    tests = sorted(df[test].unique())
    readings = df.loc[np.isfinite(df[rise])]
    if readings.empty:
        raise ValueError("No valid trend rise measurements to plot.")

    groups = readings.groupby(channel, sort=True)
    colours = plt.get_cmap("tab10" if len(groups) <= 10 else "turbo", len(groups))
    fig, ax = plt.subplots(figsize=(12, 6), layout="constrained")

    channel_width = 0.8 / len(groups)

    for index, (name, data) in enumerate(groups):
        channel_offset = (index - (len(groups) - 1) / 2) * channel_width

        for group_index, (number, rows) in enumerate(data.groupby(test)):
            bar_width = channel_width / len(rows)
            offsets = (np.arange(len(rows)) - (len(rows) - 1) / 2) * bar_width

            x = number + channel_offset + offsets
            ax.vlines(x, ymin=0, ymax=rows[rise], color=colours(index), linewidth=1.5)
            ax.scatter(x, rows[rise], color=colours(index), s=32, zorder=3,
                       label=name if group_index == 0 else None)

    ax.axhline(0, color="grey", linewidth=0.8)
    ax.set(title="Temperature trend rise by test", xlabel=test, ylabel=rise, xticks=tests)
    ax.tick_params(axis="x", labelrotation=45 if len(tests) > 20 else 0)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_axisbelow(True)
    ax.legend(title="Temperature channel", loc="upper left", bbox_to_anchor=(1.01, 1))
    output = root / "trend_rise_by_test.png"
    fig.savefig(output, dpi=150)
    plt.close(fig)
    print(f"Saved {output}")


if __name__ == "__main__":
    plot_trend_rise(PROJECT_ROOT)
