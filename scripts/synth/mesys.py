"""Synthetic Mesys wet and dry scans for every run in the shared world.

Follows docs/data-formats/mesys.md: ';' separator, CRLF, ' ' separator columns,
'Intevent', numeric profile headers with a different range per station, only L1
filled, 3 extra fields on every data row, a start-up ramp, about 0.2 % blank cells.
The planted effects
(docs/ml-investigation/PLANTED.md, 1 to 4) are applied here:
  1 the dry scan's CV follows the run's dry_cv_percent (the wet one is a bit higher),
  2 the drift of the traverse averages along the web follows md_drift_percent,
  3 the dry/wet mean ratio follows dry_wet_ratio,
  4 coatings with edge_defect are thicker in the outer 15 mm.
No real file was used; the numbers are invented.

    python3 -m scripts.synth.mesys    # writes data/synthetic/mesys/<coating_id>/*.csv
"""

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from scripts.synth.world import SEED, make_world

N_TRAVERSES = 120
STEP_MM = 1.0
STEP_X_M = 0.25  # web run between traverses
LAG_TRAVERSES = 8  # the dry station sees the same material this many traverses later
RAMP_TRAVERSES = 12  # start-up: coating weight ramps up over this many traverses
SECONDS_BETWEEN = 3
BLANK_FRACTION = 0.002
WET_TARGET = 180.0
FOIL_LEVEL = 2.5
EDGE_DEFECT_FRACTION = 0.06  # extra coat weight in the outer 15 mm
EDGE_DEFECT_MM = 15.0
OUT_DIR = "data/synthetic/mesys"

# Each station reads a different range of the web; the coating sits inside it.
STATIONS = {
    "wet": {"station": 1, "first_mm": 100.5, "points": 100, "coat": (130.5, 189.5)},
    "dry": {"station": 2, "first_mm": 120.5, "points": 100, "coat": (150.5, 209.5)},
}
GAUGE_INDEX = {"wet": 0, "dry": 1}

LANE_FIELDS = (
    "Lower Edge",
    "Upper Edge",
    "Average",
    "Plus Alarm",
    "Plus Intervent",
    "Target",
    "Minus Intevent",
    "Minus Alarm",
    "Value Offset",
)


def header_names(cd_mm):
    """The header row, quirks included: ' ' separators and stray spaces."""
    names = ["Date", "Session xPosition", "xPosition", "Scan Count"]
    names += ["Scan Count Absolute", "Average ", " ", "xPosMin", "yPosMin"]
    names += ["xPosMax", "yPosMax", " "]
    for lane in range(1, 6):
        names += [f"L{lane} {field} " for field in LANE_FIELDS]
        names.append(" ")
    names += [f"{x:.1f}" for x in cd_mm]
    return names


def coat_weights(run, gauge):
    """(mean level, target) for a gauge. Dry level = wet level times the ratio."""
    rng = np.random.default_rng([SEED, 7, run["_number"]])
    wet_level = WET_TARGET * (1.0 + rng.normal(0.0, 0.02))
    if gauge == "wet":
        return wet_level, WET_TARGET
    return wet_level * run["dry_wet_ratio"], WET_TARGET * run["dry_wet_ratio"]


def cv_budget(run, gauge, defect_sd):
    """Percent standard deviations (cd shape, point noise) that, with the MD drift and
    the edge defect, add up to the planted CV.
    """
    total = run["dry_cv_percent"] * (1.1 if gauge == "wet" else 1.0)
    remaining = total**2 - run["md_drift_percent"] ** 2 - defect_sd**2
    remaining = max(remaining, 0.3**2)
    cd_sd = np.sqrt(0.4 * remaining)
    point_sd = np.sqrt(0.6 * remaining)
    return cd_sd, point_sd


def smooth_shape(n, sd_percent, rng):
    """A gentle cross-web shape (two cosines) scaled to the standard deviation."""
    x = np.linspace(0.0, 1.0, n)
    shape = np.cos(2 * np.pi * (x + rng.uniform())) + 0.5 * np.cos(
        4 * np.pi * (x + rng.uniform())
    )
    shape = shape - shape.mean()
    return shape * (sd_percent / 100.0 / shape.std())


def render_scan(run, gauge, start=None):
    """One file for one run: (csv bytes, truth dict). truth holds what went in:
    the rounded gross profile (NaN for blanks), the lane averages, the start-up flags
    and the coated column range.
    """
    spec = STATIONS[gauge]
    rng = np.random.default_rng([SEED, run["_number"], GAUGE_INDEX[gauge]])
    shared = np.random.default_rng([SEED, 99, run["_number"]])
    cd_mm = spec["first_mm"] + STEP_MM * np.arange(spec["points"])
    coated = (cd_mm >= spec["coat"][0]) & (cd_mm <= spec["coat"][1])
    coat_index = np.flatnonzero(coated)
    width = int(coated.sum())
    level, target = coat_weights(run, gauge)

    # Edge thickening (effect 4), as a multiplier along the coated width.
    defect = np.zeros(width)
    if run["edge_defect"]:
        band = int(round(EDGE_DEFECT_MM / STEP_MM))
        defect[:band] = EDGE_DEFECT_FRACTION
        defect[width - band :] = EDGE_DEFECT_FRACTION
    defect_sd = float(defect.std() * 100.0)
    cd_sd, point_sd = cv_budget(run, gauge, defect_sd)
    cd_shape = smooth_shape(width, cd_sd, rng)

    # Material index of each traverse: the dry station sees it LAG_TRAVERSES later.
    lag = LAG_TRAVERSES if gauge == "dry" else 0
    material = np.arange(N_TRAVERSES) - lag
    last = N_TRAVERSES - LAG_TRAVERSES - 1
    position = np.clip(material, 0, last) / last
    md_sd = run["md_drift_percent"] / 100.0
    drift_phase = 1.0 if shared.uniform() < 0.5 else -1.0  # same drift in both files
    drift = drift_phase * np.sqrt(3.0) * md_sd * (2.0 * position - 1.0)
    ramp = np.clip((material + 1) / RAMP_TRAVERSES, 0.0, 1.0)
    ramp[material < 0] = 0.0  # the dry station starts over bare foil

    noise = rng.normal(0.0, point_sd / 100.0, size=(N_TRAVERSES, width))
    net = level * ramp[:, None] * (1.0 + drift[:, None] + cd_shape + defect + noise)
    gross = np.full((N_TRAVERSES, spec["points"]), FOIL_LEVEL)
    gross += rng.normal(0.0, 0.3, size=gross.shape)
    gross[:, coat_index] += net
    gross = np.round(gross, 3)
    blank = rng.random(gross.shape) < BLANK_FRACTION
    gross[blank] = np.nan
    lane_average = np.round(np.nanmean(gross[:, coat_index] - FOIL_LEVEL, axis=1), 3)

    limits = {
        "Lower Edge": cd_mm[0] - 0.5,
        "Upper Edge": cd_mm[-1] + 0.5,
        "Plus Alarm": target * 1.10,
        "Plus Intervent": target * 1.05,
        "Target": target,
        "Minus Intevent": target * 0.95,
        "Minus Alarm": target * 0.90,
        "Value Offset": -FOIL_LEVEL,  # net = gross + offset
    }
    start = start or datetime(2026, 10, 1, 9, 0, 0)
    session = np.arange(N_TRAVERSES) * STEP_X_M  # the same in both files
    x_position = session - lag * STEP_X_M  # the dry station is corrected for its offset

    names = header_names(cd_mm)
    lines = [";".join(names)]
    for i in range(N_TRAVERSES):
        row = gross[i]
        low = int(np.nanargmin(row))
        high = int(np.nanargmax(row))
        stamp = start + timedelta(seconds=SECONDS_BETWEEN * i)
        fields = [
            stamp.strftime("%Y-%m-%d %H:%M:%S"),
            f"{session[i]:.2f}",
            f"{x_position[i]:.2f}",
            str(i + 1),
            str(i + 1),
            f"{np.nanmean(row):.3f}",
            "",
            f"{x_position[i]:.2f}",
            f"{cd_mm[low]:.1f}",
            f"{x_position[i]:.2f}",
            f"{cd_mm[high]:.1f}",
            "",
        ]
        for lane in range(1, 6):
            if lane == 1:
                for field in LANE_FIELDS:
                    if field == "Average":
                        fields.append(f"{lane_average[i]:.3f}")
                    else:
                        fields.append(f"{limits[field]:.3f}")
            else:
                fields += [""] * len(LANE_FIELDS)
            fields.append("")
        for value in row:
            fields.append("" if np.isnan(value) else f"{value:.3f}")
        fields += ["", "", ""]  # the export adds 3 extra fields to every data row
        lines.append(";".join(fields))
    text = "\r\n".join(lines) + "\r\n"

    truth = {
        "profile": gross,
        "cd_mm": cd_mm,
        "lane_average": lane_average,
        "limits": limits,
        "coated_first_mm": float(cd_mm[coat_index[0]]),
        "coated_last_mm": float(cd_mm[coat_index[-1]]),
        "foil_level": FOIL_LEVEL,
        "level": float(level),
        "x_position": np.round(x_position, 2),
        "session_x_position": np.round(session, 2),
        "startup_rows": int(np.argmax(ramp >= 0.9)),
        "filename": filename_for(gauge, start),
    }
    return text.encode("ascii"), truth


def filename_for(gauge, start):
    stamp = start.strftime("%Y-%m-%d--%H-%M-%S")
    return f"{stamp}_Station_{STATIONS[gauge]['station']}_1.csv"


def numbered_world(n_runs=None):
    """The shared world with each run's zero-based number added as _number."""
    runs = make_world()
    if n_runs is not None:
        runs = runs[:n_runs]
    for number, run in enumerate(runs):
        run["_number"] = number
    return runs


def render_world(n_runs=None):
    """In memory, for tests: {coating_id: {"wet": (bytes, truth), "dry": (...)}} and
    the runs.
    """
    out = {}
    runs = numbered_world(n_runs)
    for run in runs:
        start = datetime(2026, 10, 1, 9, 0, 0) + timedelta(hours=3 * run["_number"])
        out[run["coating_id"]] = {
            gauge: render_scan(run, gauge, start) for gauge in STATIONS
        }
    return out, runs


def write_world(output_dir=OUT_DIR, n_runs=None):
    """Save the files under output_dir/<coating_id>/. Returns the paths written."""
    rendered, _ = render_world(n_runs)
    paths = []
    for coating_id, pair in rendered.items():
        folder = Path(output_dir) / coating_id
        folder.mkdir(parents=True, exist_ok=True)
        for data, truth in pair.values():
            path = folder / truth["filename"]
            path.write_bytes(data)
            paths.append(path)
    return paths


if __name__ == "__main__":
    written = write_world()
    print(f"Wrote {len(written)} files to {OUT_DIR}")
