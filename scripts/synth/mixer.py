"""Synthetic Eirich mixer logs for the shared world (scripts/synth/world.py).

Each run gets four stages: 1 addition, 2 knead, 3 and 4 dispersion. The knead stage
energy equals the run's knead_energy_kj, and the rotor-off gaps between stages add up
to its pause_total_s (each gap is at least 1 s, or two stages would merge, so a pause
of 0 becomes 3 s). The log is one row per second, and the clock rewinds at the end
as in docs/data-formats/mixer.md.

    python3 -m scripts.synth.mixer        # writes data/synthetic/mixer/MIX-*.xlsx
"""

import io
from datetime import datetime, time, timedelta
from pathlib import Path

import numpy as np
from openpyxl import Workbook

from scripts.synth.world import SEED, make_world

OUT_DIR = Path("data/synthetic/mixer")
SUMMARY_COLUMN = 17  # zero-based; 17 is column R, the layout of the real file
KNEAD_POWER_W = 600.0  # sets how long the knead stage lasts
STAGE_RPM = (3500, 3000, 2400, 2400)
HEADER = [
    "Date [yyyy-MM-dd]",
    "Time [hh:mm:ss]",
    "RotorRev [1/min]",
    "RotorPower [W]",
    "MixingPanRev [1/min]",
    "MixingPanPower [W]",
    "Temperature [°C]",
    "Total Power",
    "Cumulative Energy (J)",
]


def split_pause(total_s, rng, gaps=3):
    """Whole-second gaps, each at least 1 s, adding up to about total_s."""
    total = max(int(round(total_s)), gaps)
    shares = rng.dirichlet(np.ones(gaps))
    sizes = np.maximum(1, np.floor(shares * (total - gaps)).astype(int) + 1)
    sizes[-1] += total - int(sizes.sum())
    return [int(size) for size in sizes]


def stage_powers(energy_kj, seconds, rng):
    """Power per second, noisy, scaled so the stage adds up to energy_kj exactly."""
    raw = rng.uniform(0.8, 1.2, size=seconds)
    return raw * (energy_kj * 1000.0 / raw.sum())


def build_second_by_second(run, run_seed=SEED):
    """Lists (rotor rpm, power W) per second, and the summary values."""
    number = int(run["mixing_id"].split("-")[1])
    rng = np.random.default_rng([run_seed, number])
    knead = run["knead_energy_kj"]
    energies = [rng.uniform(8.0, 15.0), knead, rng.uniform(5.0, 12.0)]
    energies.append(rng.uniform(4.0, 9.0))
    seconds = [
        int(rng.integers(40, 80)),
        int(round(knead * 1000.0 / KNEAD_POWER_W)),
        int(rng.integers(60, 120)),
        int(rng.integers(40, 90)),
    ]
    gaps = split_pause(run["pause_total_s"], rng)
    rpm, power = [], []
    for index in range(4):
        if index > 0:
            rpm += [0] * gaps[index - 1]
            power += [0.0] * gaps[index - 1]
        rpm += [STAGE_RPM[index]] * seconds[index]
        power += list(stage_powers(energies[index], seconds[index], rng))
    summary = {
        "Total Energy": sum(energies),
        "1st Addition Energy": energies[0],
        "Knead Energy": knead,
        "Peak Power": max(power),
    }
    return rpm, power, summary


def render_run(run, summary_col=SUMMARY_COLUMN, run_seed=SEED):
    """One run as the bytes of an .xlsx file. summary_col is the zero-based
    column of the summary labels (15 is P, 17 is R); the values go in the next one.
    """
    rpm, power, summary = build_second_by_second(run, run_seed)
    number = int(run["mixing_id"].split("-")[1])
    start = datetime(2024, 4, 9, 9, 0, 0) + timedelta(days=number - 9001)
    pad = [None] * (summary_col - len(HEADER))

    book = Workbook()
    # A fixed creation time keeps the file bytes the same on every run.
    book.properties.created = start
    book.properties.modified = start
    sheet = book.active
    sheet.append(HEADER + pad)
    labels = list(summary.items())
    cumulative = 0.0
    for second in range(len(rpm)):
        stamp = start + timedelta(seconds=second)
        cumulative += power[second]
        row = [
            stamp.date(),
            stamp.time(),
            rpm[second],
            power[second] * 0.8,
            85 if rpm[second] else 0,
            power[second] * 0.1,
            25.0,
            power[second],
            cumulative,
        ]
        row += pad
        if second < len(labels):
            label, value = labels[second]
            row += [label, value, "kJ" if "Energy" in label else "W"]
        sheet.append(row)
    for back in (3, 2):  # the clock rewinds at the very end
        stamp = start + timedelta(seconds=len(rpm) - back)
        sheet.append([stamp.date(), time(stamp.hour, stamp.minute, stamp.second)])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def make_files(summary_col=SUMMARY_COLUMN, run_seed=SEED):
    """{mixing_id: xlsx bytes} for every run in the world, in memory."""
    files = {}
    for run in make_world(run_seed):
        files[run["mixing_id"]] = render_run(run, summary_col, run_seed)
    return files


def write_files(folder=OUT_DIR, summary_col=SUMMARY_COLUMN, run_seed=SEED):
    """Save the files and return their paths."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for mixing_id, data in make_files(summary_col, run_seed).items():
        path = folder / f"{mixing_id}.xlsx"
        path.write_bytes(data)
        paths.append(path)
    return paths


if __name__ == "__main__":
    print(f"wrote {len(write_files())} files to {OUT_DIR}")
