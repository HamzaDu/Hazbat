# BioLogic cycling (.mpr via galvani)

The file's modules are VMP settings, VMP data and VMP LOG.
The settings text holds a date, a free-text comment and an electrode material; the technique (GCPL) is also in
the filename. Values stay out of the repo (see `data/real/REPORT_REAL.md`).

- Read with `galvani.BioLogic.MPRfile(path).data`.
- Also store the settings comment, material and technique (galvani exposes the settings module, or take
  them from the filename) on `tbl_cycling_data`.
- Linked to a cell by choosing the cell ID at upload (existing page).
- Protocol label on every file: formation, rate_test, long_term, gitt, eis, other. Suggest it from the
  technique (GCPL = galvanostatic cycling; PEIS/GEIS = EIS) and the data.
- Put Severson et al. 2019 into the same `tbl_cycling_cycle` table
  (`source = 'severson_2019'`) so the same code later runs on BRAID files.

## Columns seen in the sample file
Checked with `scripts.mpr_inspect`:

| Column | dtype |
|--------|-------|
| `flags` | uint8 |
| `Ns` | uint16 (sequence number) |
| `time/s` | float64 |
| `dq/mA.h` | float64 |
| `(Q-Qo)/mA.h` | float64 |
| `control/V/mA` | float32 |
| `Ewe/V` | float32 |
| `I Range` | uint16 |
| `Q charge/discharge/mA.h` | float64 |
| `half cycle` | uint32 |

Differences from the usual columns:
- There is **no `cycle number`**, **no `I/mA`** and **no `mode`**. Derive the cycle by pairing half
  cycles (see "Pairing half cycles into cycles" below), not from the half cycle number alone, and the current
  from `control/V/mA` when the control mode is current (GCPL).
- Charge and discharge capacity are in one signed column, `Q charge/discharge/mA.h`. Assume it is cumulative
  within a half cycle, so take the last value of each half cycle (to be confirmed).
- See REPORT_REAL.md (internal).

## Pairing half cycles into cycles
Pair half cycles with `group_full_cycles` (`services/cycling.py`): each charge, followed by the discharge
after it, is one cycle. Do **not** use `cycle = half cycle // 2 + 1`. It happens to give the right answer for a
file that starts on a charge and whose half cycles strictly alternate, but it fails when:
- the file starts on a discharge (for example a cathode half cell), which shifts every cycle by one half;
- a half cycle is missing or dropped (`read_half_cycles` leaves out rests of 0.01 mAh or less), which flips the
  parity of every later half cycle.
The direction of each half cycle comes from the sign of its capacity change (current is positive on charge and
negative on discharge), so the pairing follows what the cell did rather than a counter.

## Settings module and per-cycle values
- The settings module (`shortname` starts `VMP Set`) is plain 8-bit text, not UTF-16. Text fields are one
  length byte followed by that many ASCII characters. The comment's length byte is at offset 7 of the module
  data and the electrode material's at offset 286. The technique is not in the settings text, so it comes
  from the filename (`GCPL`, `PEIS`, ...). `services/cycle_protocol.py` returns None for a place that does not
  look like text, so another EC-Lab version degrades to None instead of garbage.
- The current is in `control/V/mA` (a signed value in mA: positive on charge, negative on discharge). It is
  only a current when the technique is galvanostatic.
- `Q charge/discharge/mA.h` is signed and restarts at 0 in each half cycle, so the half cycle's capacity is
  the absolute change.
- Rest rows (zero current, `control/V/mA` = 0) sit at the end of a step. The voltage relaxes there with no
  capacity change, so a voltage against capacity plot shows a spurious vertical line unless they are left out.
- A short test can end in a charge with no discharge; that last cycle is kept in `tbl_cycle_summary` with
  `passed_gate = FALSE`.
- Extra per-cycle columns: energy = integral of `Ewe/V` over capacity (mWh); mean voltage = energy / capacity;
  `c_rate` = typical current / the first cycle's capacity (no nominal capacity is stored yet).
- Protocol suggestion: PEIS/GEIS gives `eis`, GITT gives `gitt`; otherwise 3 or more distinct C-rates in
  fewer than 50 cycles is `rate_test`, 50 or more cycles `long_term`, up to 5 cycles at one rate `formation`,
  anything else `other`.
