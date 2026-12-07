#!/usr/bin/env python3
# Put Severson et al. 2019 per-cycle data into tbl_cycling_data and tbl_cycle_summary
# (source = 'severson_2019'), so the cycling models run on it like on BRAID files.
# The input is a JSON file in the format described in services/cycle_tables.py; a real
# Severson .mat file must be converted to it first (needs h5py, not a dependency here).
# Re-running replaces a cell's rows.
#   python3 -m scripts.load_severson data/synthetic/cycling/severson_synthetic.json

import argparse

from services.cycle_tables import load_severson_cells, read_severson_file


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("path", help="Severson-style JSON file")
    args = parser.parse_args(argv)

    loaded = load_severson_cells(read_severson_file(args.path))
    total = 0
    for cell_id, cycling_id, n_cycles in loaded:
        total += n_cycles
        print(f"{cell_id} (file {cycling_id}): {n_cycles} cycles")
    print(f"Loaded {len(loaded)} cells, {total} cycles.")


if __name__ == "__main__":
    main()
