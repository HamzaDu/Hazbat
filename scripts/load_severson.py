#!/usr/bin/env python3
# Put Severson et al. 2019 per-cycle data into tbl_cycling_data and tbl_cycle_summary
# (source = 'severson_2019'), so the cycling models run on it like on BRAID files.
# The input is a JSON file in the format described in services/cycle_tables.py, or an
# original Severson batch .mat file (needs h5py, which is in requirements-dev.txt only).
# Re-running replaces a cell's rows.
#   python3 -m scripts.load_severson data/synthetic/cycling/severson_synthetic.json
#   python3 -m scripts.load_severson data/open/severson/<batch>.mat --prefix SEV-B2 \
#       --skip 7 8 9 15 16
# Severson et al. 2019, Nature Energy 4, 383-391, https://data.matr.io/1/

import argparse

import numpy as np

from services.cycle_tables import load_severson_cells, read_severson_file

CURVE_CYCLES = (10, 100)  # the cycles whose Qdlin curve the features need
SUMMARY_NAMES = {
    "QD": "QDischarge",
    "QC": "QCharge",
    "chargetime": "chargetime",
    "IR": "IR",
    "Tmax": "Tmax",
}


def read_array(h5, reference):
    """A MATLAB dataset (or a reference to one) as a flat float list."""
    data = h5[reference] if not hasattr(reference, "shape") else reference
    return np.asarray(data, dtype=float).ravel().tolist()


def read_severson_mat(path, prefix, skip=()):
    """The cells of an original Severson batch file (MATLAB v7.3, read with h5py) in
    the JSON file's structure. Cell IDs are prefix-01, prefix-02, ... in file order.
    skip lists 0-based positions to leave out: cells that continue in a later batch
    start again at cycle 1 and have no complete early life here.
    """
    import h5py  # only needed for .mat files

    cells = {}
    with h5py.File(path, "r") as h5:
        batch = h5["batch"]
        count = batch["summary"].shape[0]
        for position in range(count):
            if position in skip:
                continue
            summary_group = h5[batch["summary"][position, 0]]
            summary = {}
            for name, source in SUMMARY_NAMES.items():
                summary[name] = read_array(h5, summary_group[source])
            cycle_group = h5[batch["cycles"][position, 0]]
            curves = {}
            for cycle_no in CURVE_CYCLES:
                if cycle_group["Qdlin"].shape[0] < cycle_no:
                    continue
                curve = read_array(h5, cycle_group["Qdlin"][cycle_no - 1, 0])
                curves[str(cycle_no - 1)] = {"Qdlin": curve}
            life = read_array(h5, batch["cycle_life"][position, 0])
            cells[f"{prefix}-{position + 1:02d}"] = {
                "cycle_life": life[0] if life else None,
                "summary": summary,
                "cycles": curves,
            }
    return cells


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("path", help="Severson-style JSON file, or a batch .mat file")
    parser.add_argument(
        "--prefix", default="SEV", help="cell ID prefix for a .mat file"
    )
    parser.add_argument(
        "--skip", type=int, nargs="*", default=[], help="0-based cells to leave out"
    )
    args = parser.parse_args(argv)

    if args.path.endswith(".mat"):
        cells = read_severson_mat(args.path, args.prefix, set(args.skip))
    else:
        cells = read_severson_file(args.path)
    loaded = load_severson_cells(cells)
    total = 0
    for cell_id, cycling_id, n_cycles in loaded:
        total += n_cycles
        print(f"{cell_id} (file {cycling_id}): {n_cycles} cycles")
    print(f"Loaded {len(loaded)} cells, {total} cycles.")


if __name__ == "__main__":
    main()
