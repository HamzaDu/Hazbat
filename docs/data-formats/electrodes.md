# Electrode and cell-build workbook (anode_cathode_spreadsheet.xlsx)

**Scope for this run: study and propose only.** Do not load these electrodes or cells into the database
and do not change bulk upload. Write a proposal in REPORT.md ("Electrode sheet").

## Sheet `<cathode QC sheet>`: cathode disc QC (one row = one processed electrode)
- Rows 11–34 are reference values: true densities (PVDF, CB, NMC grades), the cathode
  formulation (active:CB:PVDF), and blank foil masses for each punch geometry (coin, pouch, two foil thicknesses).
- Row 35 is the header: Date, Sample ID, Al foil thickness, gross mass (mg), coating mass, coat weight (gsm),
  thickness, density before calendering, goal density, goal thickness, actual thickness after calendering,
  net thickness, actual density, % of true density, porosity, comment.
- Quirks:
  - Template and blank rows give negative masses and `#DIV/0!`.
  - Porosity is greater than 1 (nonsense) when the calendered thickness is missing.
  - Dates are only on some rows.
  - Status is written into the sample name: `dead` = disc damaged, also `ripped`, `overcalendered`,
    `(gas analysis)`.
  - Sample names encode the process, e.g. `<scale> Eirich <grade> <solids %>` (mixer scale + solids content),
    or a mixer name such as `Thinky`.
- See REPORT_REAL.md (internal).

## Sheet `<cell builds sheet>`: A7 pouch cell builds (would map to tbl_mlp)
Three tables sit side by side on the same rows. They are not one entity per row:
- **B–V, cells:** cell no, cell ID (= cathode ID), BUS cell ID, continuity, filling dates, formation status
  (free text), dry and wet mass (gives electrolyte mass), BCS channel, measured capacity, comments.
- **W–AT, cathodes:**
  - cathode ID and process steps (stacking, welding, bagging, final continuity)
  - **`Coating ID` (AC)**: a QC sample name and/or coating ID, e.g. `<number>-<scale>-<n>/ ABC-CAT-0001`, which joins
    to sheet 1's sample names
  - gross mass, specific capacity, area, foil, gsm, active fraction, active mass,
    designed capacity, areal capacity, porosity
  - **balanced anode ID (AR)**, N:P
- **AU–BK, anodes:** anode ID (rule `XXXYZZ`: gsm, build run, sequence), anode coating ID (e.g.
  `ABC-ANO-0001-120`), gross mass, specific capacity, area, Cu foil, gsm, active fraction, capacity.
- ID rules (row 5): cathode `XXYZZ` (coating, build run, sequence); anode `XXXYZZ`.
- Quirks:
  - Coating IDs appear with and without the leading zero (`ABC-CAT-1` and `ABC-CAT-0001`). The
    4-digit form is the BRAID ID.
  - `Cu-foil` is used as a placeholder anode ID.
  - Column K ("Corresponding Anode ID") is empty; the link is in AR instead.
  - Status text has typos (`Fialed`).

## What the proposal should cover
1. A `tbl_electrode` table (one row per processed electrode: polarity, coating ID, QC sample name, area,
   foil, gross and net mass, gsm, thickness before and after calendering, density, porosity, status from a
   fixed list), linking coating → electrode → cell (cathode and anode). Give SQL, but don't apply it.
2. Validation rules that catch this sheet's errors at upload (negative mass, porosity outside 0–1,
   unpadded coating IDs).
3. Which columns become ML features (gsm spread per coating, density, porosity, N:P, electrolyte mass) and
   targets (measured vs designed capacity, formation pass/fail).
4. The **Mesys → disc check**: once a coating has both a dry scan and punched discs, compare scan-predicted
   coat weight with disc gsm. That is the ground-truth test of the Mesys pipeline.
