"""Print the structure of a BioLogic .mpr file: columns, types, row count, cycles.

python3 -m scripts.mpr_inspect path/to/file.mpr
"""

import sys

from galvani import BioLogic


def main(path):
    data = BioLogic.MPRfile(path).data
    names = data.dtype.names
    print(f"rows: {len(data)}")
    print("columns:")
    for name in names:
        column = data[name]
        low = column.min()
        high = column.max()
        print(f"  {name!r:40} {str(column.dtype):10} min={low:.4g} max={high:.4g}")
    for counter in ("cycle number", "half cycle"):
        if counter in names:
            print(f"{counter}: {len(set(data[counter].tolist()))} distinct")


if __name__ == "__main__":
    main(sys.argv[1])
