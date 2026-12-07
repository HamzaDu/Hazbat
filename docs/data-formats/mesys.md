# Mesys coating scan (.csv)

Real values and check answers are kept out of the repo, in
`data/real/REPORT_REAL.md` (gitignored).

## File
- Filename: `<YYYY-MM-DD>--<HH-MM-SS>_Station_<n>_<k>.csv` (a copy may read `Station_<n> <k>.csv`, with a
  space). One session writes one file per station.
  **Station 1 = wet** (upstream, after the coater head), **Station 2 = dry** (after the oven, further down the
  line). Confirmed by Andrew.
- ASCII, CRLF line endings, `;` separator, **decimal point**, `Date` as `YYYY-MM-DD HH:MM:SS`.
- **Data rows have 3 more fields than the header** (trailing empty fields). Read with
  `index_col=False` (or trim rows to the header length), or the columns shift by one.
- Header names have stray spaces. Strip them. Separator columns are named `' '`; drop them.
- One row per traverse.
- Not linked to BRAID yet. Link at upload: the user picks the coating ID (4-digit form, e.g. `ABC-CAT-0001`)
  and wet/dry. Suggest wet/dry from the station number.

## Columns
| Group | Columns | Meaning |
|-------|---------|---------|
| Traverse | `Date`, `Session xPosition`, `xPosition`, `Scan Count`, `Scan Count Absolute`, `Average` | `Session xPosition` = metres of web run since session start (same in both files). **`xPosition` = position along the coating, already corrected for the station offset.** So rows from the wet and dry files are the same material when their `xPosition` match |
| Extremes | `xPosMin`, `yPosMin`, `xPosMax`, `yPosMax` | where the traverse's min and max were (y is cross direction, mm) |
| Lanes | `L1 …` to `L5` | `Lower/Upper Edge` (CD mm), `Average`, `Target`, `Plus/Minus Alarm`, `Plus Intervent`/`Minus Intevent` (keep the source spelling), `Value Offset` |
| Profile | numeric headers at a fixed cross-direction step. **The range differs by station** | value at each cross-direction position. Detect these columns by "header parses as a number" |

## Parser rules for the values
- Alarm, intervention and target limits are stored once per scan. The parser keeps the median of the
  `Lower/Upper Edge` values.
- The parser estimates the foil level from the profile, outside the coating, and subtracts it. Trim the edges
  using the profile, not the L1 edges.
- The coating is found as the longest run of columns above half way between the lowest and highest level of the
  median profile, then 2 mm are skipped inside each edge.
- The parser calls a traverse "coated" when its lane average is above half of the file's 90th percentile.
- Start-up: the leading traverses before the lane average first reaches the alarm band are flagged
  (`is_startup`), not deleted. If the band is never reached nothing is flagged and a warning is given. The summary uses traverses that are
  coated and not start-up (`in_summary`).
- `xPosition` can repeat over several traverses (the web stands still), so match wet to dry by grouping on
  `xPosition` (`pair_by_x_position`).
- The file carries no unit; the parser leaves `unit` NULL.
- Store blank profile cells as NULL.
- See REPORT_REAL.md (internal).

## Parser (services/mesys.py, version mesys-1)
- Rows are cut to the header length, `' '` columns are dropped and header spaces stripped; profile columns are
  the headers that parse as numbers; only lanes with data are stored.
- Summary worked out at upload, on net values over the trimmed coating of the `in_summary` traverses:
  `mean_value`; `cv_percent` (std / mean over all points); `cd_cv_percent` (CV of the mean cross-web profile);
  `md_cv_percent` (CV of the traverse means); `edge_centre_diff_percent` (outer 15 mm bands minus the middle,
  as % of the middle); `out_of_intervention_pct` (share of those traverses whose lane average is outside the
  intervention limits).
- The tables are in `migrations/006_mesys.sql`.
