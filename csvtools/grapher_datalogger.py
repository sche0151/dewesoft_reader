from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.ticker import FuncFormatter

ROOT = Path(r"C:/Users/shang/Desktop/Ausnet - P02616733 - 252108466/Datalogger/test")

HEATING_THRESHOLD_C = 40.0
RATE_LIMIT_C_PER_S = 200.0
ONSET_RATE_C_PER_S = 300.0
QUIET_INTERVALS = 10
PRE_TRIGGER_MS = 1000
POST_TRIGGER_MS = 45000
INVALID_TEMP_C = None
ROLL = 1
MIN_DOM = 50
MAX_DOM = PRE_TRIGGER_MS + 1000

def format_clock(value, _position):
    return mdates.num2date(value, tz="UTC").strftime("%M:%S.%f")[:-3]


for csv_path in sorted(ROOT.glob("*.csv")):
    df = pd.read_csv(csv_path, skiprows=11)
    channels = [col for col in df.columns if col.endswith("[C]")]
    if not channels:
        print(f"Skipping {csv_path.name}: no temperature channels")
        continue

    # print(csv_path.name, [repr(t) for t in df["Time"].head(3)])
    temps = df[channels].apply(pd.to_numeric, errors="coerce")
    clock = pd.to_datetime(df["Time"], format="%H:%M:%S.%f")
    

    # Keep the timeline increasing if the recording crosses midnight.
    midnight = clock.diff() < pd.Timedelta(hours=-12)
    clock = clock + pd.to_timedelta(midnight.cumsum(), unit="D")

    dt = clock.diff().dt.total_seconds()
    dt = dt.where(dt > 0)

    onset_rate = temps.diff().abs().div(dt, axis=0)
    noise_started = onset_rate.gt(ONSET_RATE_C_PER_S).any(axis=1)

    if not noise_started.any():
        print(f"Skipping {csv_path.name}: no noise onset detected")
        continue

    trigger_time = clock.loc[noise_started].iloc[0]

    start = trigger_time - pd.Timedelta(milliseconds=PRE_TRIGGER_MS)
    end = trigger_time + pd.Timedelta(milliseconds=POST_TRIGGER_MS)
    keep = clock.between(start, end)

    dt = clock.diff().dt.total_seconds()
    dt = dt.where(dt > 0)
    post_trigger_interval = clock.shift() >= trigger_time

    fig, axes = plt.subplots(
        len(channels), 1, sharex=True, squeeze=False,
        figsize=(12, 3 * len(channels)), layout="constrained",
    )

    for ax, channel in zip(axes[:, 0], channels):
        raw = temps[channel]

        # Find the first sustained run of low rates using the full recording.
        rate = raw.diff().abs() / dt
        quiet = post_trigger_interval & rate.le(RATE_LIMIT_C_PER_S)
        confirmed = quiet.rolling(QUIET_INTERVALS).sum().eq(QUIET_INTERVALS)

        noisy = keep & (clock >= trigger_time)
        if confirmed.any():
            # The first quiet sample is three intervals before confirmation.
            settled_at = clock.shift(QUIET_INTERVALS).loc[confirmed.idxmax()]
            noisy &= clock < settled_at

        plotted = raw.copy()
        if INVALID_TEMP_C is not None:
            plotted = plotted.mask(plotted.eq(INVALID_TEMP_C))

        plotted.loc[noisy] = plotted.loc[noisy].rolling(ROLL, min_periods=1).mean()
        visible = plotted.loc[keep]

        ax.plot(clock.loc[keep], visible, linewidth=0.8)
        ax.axvline(trigger_time, color="red", linestyle="--", linewidth=1)
        ax.annotate(
            f"Event start {trigger_time.strftime('%M:%S.%f')[:-3]}",
            xy=(trigger_time, 0.95), xycoords=("data", "axes fraction"),
            xytext=(-5, 0), textcoords="offset points",
            color="red", va="top", ha="right"
        )
        ax.set(title=channel, ylabel="Temperature (°C)")
        ax.grid(True, linewidth=0.5, linestyle="--", alpha=0.4)

        # Preserve your y-axis rule using the first and last available readings.
        quiet_visible = plotted.loc[keep & ~noisy].dropna()
        quiet_visible = quiet_visible[quiet_visible.abs() < float("inf")]

        if not quiet_visible.empty:
            lowtemp = quiet_visible.min()
            hightemp = quiet_visible.max()
            padding = 0.05 * (hightemp - lowtemp) if hightemp > lowtemp else 0.5
            ax.set_ylim(lowtemp - padding, hightemp + padding)
            peak_time = clock.loc[quiet_visible.idxmax()]
            ax.plot(peak_time, hightemp, marker=".", color="green", zorder=5)
            ax.annotate(
                f"Max {hightemp:.1f} °C",
                xy=(peak_time, hightemp),
                xytext=(0, 8), textcoords="offset points",
                ha="center", va="bottom", color="darkgreen",
            )

    axes[-1, 0].xaxis.set_major_formatter(FuncFormatter(format_clock))
    for ax in axes[:, 0]:
        ax.tick_params(axis="x", labelbottom=True)
        ax.set_xlabel("Recorded time (MM:SS.mmm)")

    output_path = csv_path.with_suffix(".png")
    # output_path = csv_path.with_name(f"{csv_path.stem}_smoothed.png")
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    print(f"Saved {output_path}")