# Eirich mixer log (.xlsx)

Parsed by `services/mixing.py` (`parse_mixer_xlsx`, `find_stages`). See REPORT_REAL.md (internal).

- Columns: `Date`, `Time`, two unnamed elapsed-time columns, `RotorRev`, `RotorSpeed`, `RotorPower`,
  `MixingPanRev`, `MixingPanSpeed`, `MixingPanPower`, `StopWatch`, `Temperature`, `Total Power`,
  `Cumulative Energy (J)`, `kJ`, `kWh`, then the summary block.
- **Known bug:** the summary block (Total Energy, 1st Addition Energy, Knead Energy, Peak Power) can be in
  columns **R:S**. The parser only looks in P:Q (`Unnamed: 15/16`), so it silently stores no
  summary. Allowed fix on this branch: find the labels in any column and take the value in the next column,
  with a test for both layouts.
- Linked to coatings by `tbl_coating.mixing_id`.
- See REPORT_REAL.md (internal).
