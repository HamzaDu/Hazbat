"""BET surface area on a material's BET tab (tbl_bet_measurement).

Imports Micromeritics text exports: the "Isotherm" file (adsorption then desorption
points, p/p° and quantity adsorbed in cm³/g STP) and, optionally, the "Summary" file
(BET area, slope, intercept, C, Qm, correlation coefficient, cross-sectional area).
The export does not hold the fit range, so BRAID refits the isotherm to find the range
that reproduces the instrument's slope and intercept, and also looks for the longest
range that meets the ISO 9277:2022 Annex B criteria.

Checks follow ISO 9277:2022 (clauses 5, 6.2, 7.2, 8, 9 and Annex B); the ones that are
not in the standard are labelled BRAID checks. Checks only flag a result, never block
it. The operator's name is never imported (GDPR); an optional pseudonymous lab code can
be entered instead.

The parsed files wait under uploads/bet/pending/ between the import steps, named by a
random token.
"""

import json
import math
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

from core.db import get_connection as db_connection

PENDING_DIR = Path("uploads/bet/pending")
PENDING_MAX_AGE_S = 24 * 3600
MAX_BET_BYTES = 2 * 1024 * 1024
MIN_POINTS = 3  # ISO 9277:2022 cl. 6.2
MAX_RANGE_P = 0.35  # upper limit of the search for a BET range (Annex B)
MIN_RANGE_P = 0.005
STP_CM3_PER_MOL = 22414.0
AVOGADRO = 6.02214076e23

# Adsorptive -> (label, bath temperature K, cross-sectional area nm²), ISO 9277 Annex A
ADSORBATES = {
    "n2": ("N₂ · 77 K", 77.4, 0.162),
    "kr": ("Kr · 77 K", 77.4, 0.202),
    "ar": ("Ar · 87 K", 87.3, 0.142),
}
METHODS = {
    "static_volumetric": "Static volumetric",
    "flow": "Flow (carrier gas)",
    "gravimetric": "Gravimetric",
}
EVALUATIONS = {"multipoint": "Multipoint", "single_point": "Single-point"}
DEGAS_MODES = {"vacuum": "Vacuum", "flow": "Inert gas flow"}
P0_SOURCES = {"measured": "Measured", "bath": "From bath temperature"}

# Material class -> (label, examples, usual BET range m²/g, default degas °C, gas hint,
# oxide surface). Advisory only: starting values, to be confirmed by the lab.
CLASSES = {
    "layered_oxide": (
        "Layered oxide",
        "NMC, NCA, LCO",
        (0.2, 1.5),
        150,
        "N₂; Kr if ≤ 1 m²/g",
        True,
    ),
    "spinel": ("Spinel", "LMO, LNMO", (0.3, 2.0), 150, "N₂; Kr if ≤ 1 m²/g", True),
    "olivine": ("Olivine", "LFP, LMFP (C-coated)", (8.0, 25.0), 150, "N₂", True),
    "titanate": ("Titanate", "LTO", (2.0, 20.0), 200, "N₂", True),
    "graphite": ("Graphite", "natural, synthetic", (1.0, 10.0), 300, "N₂", False),
    "hard_carbon": (
        "Hard / soft carbon",
        "Na-ion, Li-ion anodes",
        (2.0, 20.0),
        300,
        "N₂; Ar 87 K for micropores",
        False,
    ),
    "silicon": ("Silicon / SiOx", "nano-Si, SiOx, Si/C", (1.0, 60.0), 120, "N₂", False),
    "conductive_carbon": (
        "Conductive carbon",
        "carbon black, CNT",
        (40.0, 1500.0),
        300,
        "N₂; Ar 87 K for micropores",
        False,
    ),
    "other": ("Other", "", None, 150, "N₂", False),
}

# Summary line -> key. Matched on the label before the colon, lower case, letters only.
SUMMARY_LABELS = {
    "betsurfacearea": "area",
    "slope": "slope",
    "yintercept": "intercept",
    "c": "c",
    "qm": "qm",
    "correlationcoefficient": "r",
    "molecularcrosssectionalarea": "cross_section",
}
SUMMARY_FIELDS = {  # key -> (label, unit)
    "area": ("BET surface area", "m²/g"),
    "c": ("C constant", ""),
    "qm": ("Qm (monolayer)", "cm³/g STP"),
    "slope": ("Slope", "g/cm³ STP"),
    "intercept": ("Y-intercept", "g/cm³ STP"),
    "r": ("Correlation coefficient", ""),
    "cross_section": ("Cross-sectional area", "nm²"),
}

QC_LABELS = {
    "pass": "Pass",
    "review": "Review",
    "fail": "Fail",
    "none": "Not checkable",
}

# Details entered at step 2 (the export does not hold them): name -> (label, kind)
DETAILS = {
    "sample_name": ("Sample name", "text"),
    "measured_date": ("Analysis date", "date"),
    "material_class": ("Material class", "choice"),
    "adsorbate": ("Adsorbate", "choice"),
    "p0_kpa": ("p° (kPa)", "num"),
    "p0_source": ("p° source", "choice"),
    "gas_purity_pct": ("Gas purity (%)", "num"),
    "sample_mass_g": ("Degassed sample mass (g)", "num"),
    "degas_temp_c": ("Degas temperature (°C)", "num"),
    "degas_time_h": ("Degas time (h)", "num"),
    "degas_mode": ("Degas mode", "choice"),
    "method": ("Method", "choice"),
    "evaluation": ("Evaluation", "choice"),
    "instrument": ("Instrument", "text"),
    "reference_material": ("Reference material check", "text"),
    "operator_code": ("Operator lab code", "text"),
}
REQUIRED_DETAILS = ("sample_mass_g", "degas_temp_c", "degas_time_h")
CHOICES = {
    "material_class": CLASSES,
    "adsorbate": ADSORBATES,
    "p0_source": P0_SOURCES,
    "degas_mode": DEGAS_MODES,
    "method": METHODS,
    "evaluation": EVALUATIONS,
}
OPERATOR_CODE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
TOKEN_PATTERN = re.compile(r"^[0-9a-f]{32}$")
NUMBER = re.compile(r"[-+]?\d[\d,]*\.?\d*(?:[eE][-+]?\d+)?")


def get_connection(read_only=False):
    """A connection that sends text as UTF-8: the exports hold °, ³ and ² and some
    databases would otherwise make psycopg2 encode them as ASCII and fail."""
    conn = db_connection(read_only=read_only)
    conn.set_client_encoding("UTF8")
    return conn


class BetError(ValueError):
    """A file or an import was rejected; the message is shown to the user."""


# --- Reading the exports ------------------------------------------------------------


def decode(data: bytes) -> str:
    """Text of an export: UTF-8 (with or without BOM), UTF-16 or Windows-1252."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return text.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")


def squash(label: str) -> str:
    return re.sub(r"[^a-z]", "", (label or "").lower())


def first_number(text: str):
    match = NUMBER.search(text or "")
    if not match:
        return None
    try:
        return float(match.group().replace(",", ""))
    except ValueError:
        return None


def parse_summary(text: str) -> dict:
    """{key: value} from a Summary export, plus "lines" with every label and value."""
    values = {"lines": {}}
    for line in text.split("\n"):
        if ":" not in line:
            continue
        label, value = line.split(":", 1)
        label, value = label.strip(), value.strip()
        if not label or not value:
            continue
        values["lines"][label] = value
        key = SUMMARY_LABELS.get(squash(label))
        if key and key not in values:
            values[key] = first_number(value)
            if key == "area" and "±" in value:
                values["area_err"] = first_number(value.split("±", 1)[1])
    if "area" not in values and "qm" not in values:
        raise BetError("No BET results found in the summary file.")
    return values


def parse_isotherm(text: str) -> dict:
    """Adsorption and desorption points from an Isotherm export, with the sample and
    analysis template names from the block headers ("template : sample : Adsorption").
    """
    result = {"ads": [], "des": [], "sample": "", "template": ""}
    current = None
    for line in text.split("\n"):
        stripped = line.strip()
        lower = stripped.lower()
        if lower.endswith(("adsorption", "desorption")) and ":" in stripped:
            parts = [p.strip() for p in stripped.split(":")]
            current = "ads" if lower.endswith("adsorption") else "des"
            if len(parts) >= 3:
                result["template"] = result["template"] or parts[0]
                result["sample"] = result["sample"] or parts[1]
            continue
        if current is None:
            continue
        cells = re.split(r"[\t,;]+|\s{2,}", stripped)
        if len(cells) < 2:
            continue
        try:
            p, q = float(cells[0]), float(cells[1])
        except ValueError:
            continue
        if 0 < p < 1.05 and q >= 0:
            result[current].append((p, q))
    result["template"] = re.sub(r"^TEMPLATE_", "", result["template"])
    if len(result["ads"]) < MIN_POINTS:
        raise BetError("No adsorption points found in the isotherm file.")
    result["ads"].sort()
    return result


def read_files(files) -> dict:
    """{"isotherm": ..., "summary": ... or None, "filenames": [...]} from the uploaded
    (filename, bytes) pairs; each file is recognised by its content. Raises BetError."""
    isotherm = None
    summary = None
    names = []
    for filename, data in files:
        if not data:
            continue
        if len(data) > MAX_BET_BYTES:
            raise BetError("Each file must be smaller than 2 MB.")
        text = decode(data)
        lower = text.lower()
        names.append(Path(filename or "").name)
        if "adsorption" in lower and "relative pressure" in lower:
            isotherm = parse_isotherm(text)
        elif "bet surface area" in lower or "qm" in lower:
            summary = parse_summary(text)
        else:
            raise BetError(
                f"{Path(filename or '').name or 'A file'} is neither a BET summary nor "
                "an isotherm export."
            )
    if isotherm is None:
        raise BetError(
            "Add the isotherm export: BRAID needs the raw points to check the fit."
        )
    return {"isotherm": isotherm, "summary": summary, "filenames": names}


# --- BET fits -----------------------------------------------------------------------


def interpolate(points, p):
    """Quantity adsorbed at p by linear interpolation, or None outside the points."""
    for (p1, q1), (p2, q2) in zip(points, points[1:], strict=False):
        if p1 <= p <= p2 and p2 > p1:
            return q1 + (q2 - q1) * (p - p1) / (p2 - p1)
    return None


def pressure_at(points, q):
    """p/p° where the isotherm first reaches q, or None."""
    for (p1, q1), (p2, q2) in zip(points, points[1:], strict=False):
        if q1 <= q <= q2 and q2 > q1:
            return p1 + (p2 - p1) * (q - q1) / (q2 - q1)
    return None


def fit(points, cross_section=0.162):
    """Linear BET fit of (p/p°, Q) points: slope, intercept, R², Qm, C, area (m²/g),
    the p/p° where the isotherm reaches Qm and whether Q(1−p/p°) keeps rising."""
    n = len(points)
    xs = [p for p, _ in points]
    ys = [p / (q * (1 - p)) for p, q in points]
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = 0.0
    for x, y in zip(xs, ys, strict=True):
        sxy += (x - mx) * (y - my)
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = sxy * sxy / (sxx * syy) if syy else 1.0
    qm = 1 / (slope + intercept) if slope + intercept > 0 else None
    c = slope / intercept + 1 if intercept else None
    area = qm / STP_CM3_PER_MOL * AVOGADRO * cross_section * 1e-18 if qm else None
    rosq = [q * (1 - p) for p, q in points]
    rising = True
    for a, b in zip(rosq, rosq[1:], strict=False):
        if b < a:
            rising = False
    return {
        "lo": xs[0],
        "hi": xs[-1],
        "points": n,
        "slope": slope,
        "intercept": intercept,
        "r2": r2,
        "qm": qm,
        "c": c,
        "area": area,
        "rising": rising,
        "p_mono_c": 1 / (math.sqrt(c) + 1) if c and c > 0 else None,
    }


def windows(ads):
    """Every run of at least MIN_POINTS consecutive adsorption points in the BET search
    region, as (start, end) indexes."""
    idx = [i for i, (p, _q) in enumerate(ads) if MIN_RANGE_P <= p <= MAX_RANGE_P]
    out = []
    for a in range(len(idx)):
        for b in range(a + MIN_POINTS - 1, len(idx)):
            out.append((idx[a], idx[b] + 1))
    return out


def with_nm(result, ads):
    """Adds the p/p° at which the isotherm reaches the monolayer (Annex B (c))."""
    result["p_mono"] = pressure_at(ads, result["qm"]) if result["qm"] else None
    return result


def instrument_range(ads, summary, cross_section):
    """The fit over the run of points that reproduces the instrument's slope and
    intercept (the export does not say which points it used), or None."""
    if not summary or summary.get("slope") is None or summary.get("intercept") is None:
        return None
    best = None
    best_score = None
    for a, b in windows(ads):
        f = fit(ads[a:b], cross_section)
        score = abs(f["slope"] - summary["slope"]) / abs(summary["slope"])
        score += abs(f["intercept"] - summary["intercept"]) / max(
            abs(summary["slope"]) * 1e-3, abs(summary["intercept"])
        )
        if best_score is None or score < best_score:
            best, best_score = f, score
    if best is None or best_score > 0.05:
        return None
    return with_nm(best, ads)


def valid_range(ads, cross_section):
    """The longest run of points meeting the Annex B criteria (C > 0, Q(1−p/p°) rising,
    p/p° at nm inside the range), preferring R² ≥ 0.999 and then the best R²."""
    best = None
    best_key = None
    for a, b in windows(ads):
        f = fit(ads[a:b], cross_section)
        if not (f["intercept"] > 0 and f["rising"] and f["qm"]):
            continue
        with_nm(f, ads)
        if f["p_mono"] is None or not f["lo"] <= f["p_mono"] <= f["hi"]:
            continue
        key = (f["r2"] >= 0.999, f["points"], f["r2"])
        if best_key is None or key > best_key:
            best, best_key = f, key
    return best


# --- Checks -------------------------------------------------------------------------


def check(state, label, detail, ref):
    """One check: state is pass, fail, warn, info or na."""
    return {"state": state, "label": label, "detail": detail, "ref": ref}


def desorption_offset(ads, des):
    """(points below, points compared, smallest gap, largest gap) of desorption under
    adsorption below p/p° 0.35, where a reversible isotherm should overlap."""
    compared = 0
    below = []
    for p, q in des:
        if p > MAX_RANGE_P:
            continue
        qa = interpolate(ads, p)
        if qa is None:
            continue
        compared += 1
        if qa - q > max(0.002, 0.01 * qa):
            below.append(qa - q)
    return len(below), compared, min(below, default=0.0), max(below, default=0.0)


def isotherm_type(ads, des):
    """A rough IUPAC type: I (plateau), IV (hysteresis loop) or II."""
    q10 = interpolate(ads, 0.1)
    q90 = interpolate(ads, 0.9)
    if q10 and q90 and q10 > 0.8 * q90:
        note = "plateau at low p/p°: microporous. Report an apparent BET area (Annex B)"
        return "I", note
    for p, q in des:
        if 0.4 <= p <= 0.95:
            qa = interpolate(ads, p)
            if qa and q > qa * 1.05:
                return "IV", "hysteresis loop: mesoporous"
    return "II", "no hysteresis: non-porous or macroporous"


def fit_checks(f, ads):
    """ISO 9277:2022 checks of one fit."""
    if f is None:
        return [
            check(
                "fail",
                "BET range",
                "No range of points gives a usable BET fit",
                "cl. 7.2",
            )
        ]
    c = f["c"]
    out = [
        check(
            "pass" if f["intercept"] > 0 else "fail",
            "Intercept positive",
            f"{f['intercept']:.4g} · a negative intercept means BET does not apply",
            "cl. 7.2",
        ),
        check(
            "pass" if f["points"] >= MIN_POINTS else "fail",
            "At least 3 points in the range",
            f"{f['points']} points, p/p° {f['lo']:.3f}–{f['hi']:.3f}",
            "cl. 6.2",
        ),
    ]
    if c is None or c <= 0:
        out.append(
            check(
                "fail",
                "C positive",
                "C is not positive: outside the BET range",
                "Annex B (a)",
            )
        )
    else:
        out.append(check("pass", "C positive", f"C = {c:,.0f}", "Annex B (a)"))
        if c > 200:
            out.append(
                check(
                    "warn",
                    "C between 100 and 200",
                    f"C = {c:,.0f} · above 200 may mean micropores, "
                    "so the Annex B criteria apply",
                    "cl. 7.2",
                )
            )
        elif c < 100:
            out.append(
                check(
                    "info",
                    "C between 100 and 200",
                    f"C = {c:,.0f} · below 100 the monolayer knee is less distinct",
                    "cl. 7.2",
                )
            )
        else:
            out.append(
                check("pass", "C between 100 and 200", f"C = {c:,.0f}", "cl. 7.2")
            )
    out.append(
        check(
            "pass" if f["rising"] else "fail",
            "Q(1−p/p°) rises across the range",
            "Rises throughout"
            if f["rising"]
            else "Falls inside the range: the range runs past its maximum",
            "Annex B (b)",
        )
    )
    pm = f.get("p_mono")
    inside = pm is not None and f["lo"] <= pm <= f["hi"]
    out.append(
        check(
            "pass" if inside else "fail",
            "p/p° at nm inside the range",
            (
                f"Isotherm reaches nm at p/p° {pm:.3f}; "
                f"range {f['lo']:.3f}–{f['hi']:.3f}"
                if pm is not None
                else "The isotherm never reaches nm"
            ),
            "Annex B (c)",
        )
    )
    return out


def braid_checks(f, iso, details):
    """Checks that are not in the standard, and the low-area hint of cl. 5."""
    ads, des = iso["ads"], iso["des"]
    out = []
    if f is not None:
        out.append(
            check(
                "pass" if f["r2"] >= 0.999 else "warn",
                "Linear: R² ≥ 0.999",
                f"{f['r2']:.5f} (the standard asks for a straight line)",
                "BRAID",
            )
        )
        pm, pc = f.get("p_mono"), f.get("p_mono_c")
        if pm and pc:
            apart = abs(pc - pm) / pm * 100
            out.append(
                check(
                    "pass" if apart <= 10 else "warn",
                    "1/(√C+1) agrees with p/p° at nm (±10 %)",
                    f"{pc:.3f} vs {pm:.3f} ({apart:.0f} % apart) · IUPAC 2015 check",
                    "BRAID",
                )
            )
    below, compared, low, high = desorption_offset(ads, des)
    if compared:
        if below > compared / 2:
            out.append(
                check(
                    "fail",
                    "Desorption not below adsorption",
                    f"Below by {low:.3f}–{high:.3f} cm³/g at {below} of {compared} "
                    "points under p/p° 0.35 (instrument artefact)",
                    "BRAID",
                )
            )
        else:
            out.append(
                check(
                    "pass",
                    "Desorption not below adsorption",
                    f"{compared} points compared",
                    "BRAID",
                )
            )
    area = f["area"] if f else None
    gas = details.get("adsorbate") or "n2"
    mass = details.get("sample_mass_g")
    if area is not None and gas != "kr" and area <= 1:
        tube = f" · {area * mass:.2f} m² in the tube" if mass else ""
        out.append(
            check(
                "warn",
                "Low area: consider krypton",
                f"{area:.3f} m²/g is about 1 m²/g or lower{tube}",
                "cl. 5",
            )
        )
    kind, note = isotherm_type(ads, des)
    out.append(check("info", f"Isotherm type {kind}", note, "BRAID"))
    return out


def report_checks(details, summary):
    """What the test report of cl. 8 needs that the export does not hold."""
    out = []
    p0 = details.get("p0_kpa")
    out.append(
        check(
            "pass" if p0 else "warn",
            "p° recorded",
            f"{p0:g} kPa · {P0_SOURCES.get(details.get('p0_source'), '—')}"
            if p0
            else "Not entered",
            "cl. 6.2",
        )
    )
    purity = details.get("gas_purity_pct")
    if purity is None:
        out.append(check("na", "Gas purity ≥ 99.999 %", "Not entered", "cl. 6.2"))
    else:
        out.append(
            check(
                "pass" if purity >= 99.999 else "warn",
                "Gas purity ≥ 99.999 %",
                f"{purity:g} %",
                "cl. 6.2",
            )
        )
    ref = details.get("reference_material")
    out.append(
        check(
            "pass" if ref else "warn",
            "Reference material check",
            ref or "Not entered",
            "cl. 8 k, 9",
        )
    )
    code = details.get("operator_code")
    out.append(
        check(
            "pass" if code else "na",
            "Operator (lab code)",
            code or "Optional · no names are stored",
            "cl. 8 b",
        )
    )
    if summary and summary.get("cross_section"):
        expected = ADSORBATES.get(details.get("adsorbate") or "n2", ADSORBATES["n2"])[2]
        same = abs(summary["cross_section"] - expected) < 0.002
        out.append(
            check(
                "pass" if same else "warn",
                "Cross-sectional area matches the adsorbate",
                f"{summary['cross_section']:g} nm² in the file · "
                f"{expected:g} nm² expected",
                "Annex A",
            )
        )
    return out


def context_checks(f, iso, details):
    """Advisory checks from the material class."""
    key = details.get("material_class") or "other"
    label, _examples, usual, _degas, gas_hint, oxide = CLASSES.get(
        key, CLASSES["other"]
    )
    out = []
    if usual and f and f["area"] is not None:
        lo, hi = usual
        inside = lo <= f["area"] <= hi
        out.append(
            check(
                "pass" if inside else "warn",
                f"Within the usual range for {label.lower()} ({lo:g}–{hi:g} m²/g)",
                f"{f['area']:.3f} m²/g",
                "BRAID",
            )
        )
    if oxide and (details.get("adsorbate") or "n2") == "n2":
        out.append(
            check(
                "info",
                "Oxide surface: N₂ area can be about 20 % off",
                "Ar at 87 K is recommended for hydroxylated surfaces",
                "Annex A note a",
            )
        )
    template = iso.get("template") or ""
    if (
        template
        and "carbon" in template.lower()
        and "carbon" not in key
        and key != "graphite"
    ):
        out.append(
            check(
                "warn",
                "Analysis template suits the material",
                f"“{template}” is a carbon template",
                "BRAID",
            )
        )
    return out


def qc_status(checks_list) -> str:
    """fail when BET does not apply (intercept or C), review when any fit or quality
    check fails or warns, else pass. Context and report checks never change it."""
    states = {c["label"]: c["state"] for c in checks_list}
    if states.get("Intercept positive") == "fail" or states.get("C positive") == "fail":
        return "fail"
    if states.get("BET range") == "fail":
        return "fail"
    for c in checks_list:
        if c["state"] in ("fail", "warn"):
            return "review"
    return "pass"


def evaluate(data: dict, details: dict, headline: str = "instrument") -> dict:
    """Both fits and every check for a parsed import and the step 2 details. The checks
    are of the instrument's fit, or of the valid range when headline is "valid"."""
    iso, summary = data["isotherm"], data["summary"]
    gas = details.get("adsorbate") or "n2"
    cross = ADSORBATES.get(gas, ADSORBATES["n2"])[2]
    if summary and summary.get("cross_section"):
        cross = summary["cross_section"]
    ads = iso["ads"]
    inst = instrument_range(ads, summary, cross)
    valid = valid_range(ads, cross)
    if (
        valid
        and inst
        and abs(valid["lo"] - inst["lo"]) < 1e-9
        and abs(valid["hi"] - inst["hi"]) < 1e-9
    ):
        valid = None  # the instrument range is already valid
    main = valid if headline == "valid" and valid else (inst or valid)
    fit_list = fit_checks(main, ads)
    quality = braid_checks(main, iso, details)
    groups = [
        ("Fit validity · ISO 9277:2022", "cl. 6.2, 7.2 and Annex B", fit_list),
        ("BRAID checks", "not in the standard · in-house", quality),
        (
            "Report · ISO 9277 cl. 8",
            "what the export does not hold",
            report_checks(details, summary),
        ),
        ("Material context", "advisory only", context_checks(main, iso, details)),
    ]
    qc = qc_status(fit_list + quality)
    valid_qc = (
        qc_status(fit_checks(valid, ads) + braid_checks(valid, iso, details))
        if valid
        else None
    )
    return {
        "instrument": inst,
        "valid": valid,
        "main": main,
        "groups": groups,
        "qc": qc,
        "valid_qc": valid_qc,
        "cross_section": cross,
    }


# --- Step 2 details -----------------------------------------------------------------


def number(text):
    try:
        value = float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def details_from_form(form, data=None) -> dict:
    """The d_<name> values of a form or query, cleaned, with defaults from the files."""
    details = {}
    for name, (_label, kind) in DETAILS.items():
        raw = (form.get(f"d_{name}") or "").strip()[:120]
        if kind == "num":
            details[name] = number(raw) if raw else None
        elif kind == "choice":
            details[name] = raw if raw in CHOICES[name] else None
        elif kind == "date":
            try:
                details[name] = (
                    datetime.strptime(raw, "%Y-%m-%d").date() if raw else None
                )
            except ValueError:
                details[name] = None
        else:
            details[name] = raw or None
    if details["operator_code"] and not OPERATOR_CODE.match(details["operator_code"]):
        details["operator_code"] = None
    summary = (data or {}).get("summary") or {}
    if not details["adsorbate"]:
        details["adsorbate"] = adsorbate_from(summary.get("cross_section"))
    if not details["sample_name"] and data:
        details["sample_name"] = data["isotherm"].get("sample") or None
    details["material_class"] = details["material_class"] or "other"
    details["method"] = details["method"] or "static_volumetric"
    details["evaluation"] = details["evaluation"] or "multipoint"
    details["degas_mode"] = details["degas_mode"] or "vacuum"
    details["p0_source"] = details["p0_source"] or "measured"
    return details


def adsorbate_from(cross_section) -> str:
    """The adsorbate whose Annex A cross-section matches the file's, else N₂."""
    if cross_section:
        for key, (_label, _t, area) in ADSORBATES.items():
            if abs(area - cross_section) < 0.002:
                return key
    return "n2"


def class_from_chemistry(chemistry: str) -> str:
    """A guess at the material class from the material's chemistry text."""
    text = (chemistry or "").lower()
    guesses = [
        ("lfp", "olivine"),
        ("lmfp", "olivine"),
        ("phosphate", "olivine"),
        ("lnmo", "spinel"),
        ("lmo", "spinel"),
        ("spinel", "spinel"),
        ("lto", "titanate"),
        ("titanate", "titanate"),
        ("graphite", "graphite"),
        ("hard carbon", "hard_carbon"),
        ("soft carbon", "hard_carbon"),
        ("silicon", "silicon"),
        ("siox", "silicon"),
        ("si/c", "silicon"),
        ("carbon black", "conductive_carbon"),
        ("super p", "conductive_carbon"),
        ("cnt", "conductive_carbon"),
        ("nmc", "layered_oxide"),
        ("nca", "layered_oxide"),
        ("lco", "layered_oxide"),
        ("ncm", "layered_oxide"),
    ]
    for word, key in guesses:
        if word in text:
            return key
    return "other"


def missing_details(details) -> list:
    return [DETAILS[name][0] for name in REQUIRED_DETAILS if details.get(name) is None]


def details_query(details) -> dict:
    """The details as d_<name> query parameters."""
    out = {}
    for name in DETAILS:
        value = details.get(name)
        if value is None:
            continue
        out[f"d_{name}"] = (
            value.isoformat()
            if hasattr(value, "isoformat")
            else (f"{value:g}" if isinstance(value, float) else value)
        )
    return out


# --- Waiting files between steps ----------------------------------------------------


def clear_old_pending():
    if not PENDING_DIR.exists():
        return
    cutoff = time.time() - PENDING_MAX_AGE_S
    for path in PENDING_DIR.iterdir():
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)


def save_pending(material_id: str, user_key: str, files) -> str:
    """Reads the files and keeps what was read for the next steps; returns a token."""
    data = read_files(files)
    clear_old_pending()
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    data["material_id"] = material_id
    data["user"] = user_key
    (PENDING_DIR / f"{token}.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    return token


def load_pending(token: str, material_id: str, user_key: str):
    """The parsed import, or None if there is none for this material and user."""
    if not TOKEN_PATTERN.match(token or ""):
        return None
    path = PENDING_DIR / f"{token}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("material_id") != material_id or data.get("user") != user_key:
        return None
    data["isotherm"]["ads"] = [tuple(p) for p in data["isotherm"]["ads"]]
    data["isotherm"]["des"] = [tuple(p) for p in data["isotherm"]["des"]]
    return data


def drop_pending(token: str):
    if TOKEN_PATTERN.match(token or ""):
        (PENDING_DIR / f"{token}.json").unlink(missing_ok=True)


# --- Database -----------------------------------------------------------------------

FIT_COLUMNS = (
    "lo",
    "hi",
    "points",
    "slope",
    "intercept",
    "r2",
    "qm",
    "c",
    "area",
    "p_mono",
)


def fit_values(prefix, f) -> dict:
    return {f"{prefix}_{k}": (f[k] if f else None) for k in FIT_COLUMNS}


def save_measurement(material_id, data, details, headline, filenames=None) -> int:
    """Stores one measurement with both fits; headline is "instrument" or "valid"."""
    if missing_details(details):
        raise BetError(
            "Enter " + ", ".join(missing_details(details)).lower() + " at step 2."
        )
    result = evaluate(data, details, headline)
    if headline == "valid" and result["valid"] is None:
        headline = "instrument"
    chosen = result["main"]
    qc = result["qc"]
    summary = data["summary"] or {}
    iso = data["isotherm"]
    measured = details.get("measured_date")
    values = {
        "material_id": material_id,
        "sample_name": details.get("sample_name"),
        "measured_at": datetime.combine(measured, datetime.min.time())
        if measured
        else None,
        "material_class": details.get("material_class"),
        "analysis_template": iso.get("template") or None,
        "adsorbate": details.get("adsorbate"),
        "cross_section_nm2": result["cross_section"],
        "p0_kpa": details.get("p0_kpa"),
        "p0_source": details.get("p0_source"),
        "gas_purity_pct": details.get("gas_purity_pct"),
        "sample_mass_g": details.get("sample_mass_g"),
        "degas_temp_c": details.get("degas_temp_c"),
        "degas_time_h": details.get("degas_time_h"),
        "degas_mode": details.get("degas_mode"),
        "method": details.get("method"),
        "evaluation": details.get("evaluation"),
        "instrument": details.get("instrument"),
        "reference_material": details.get("reference_material"),
        "operator_code": details.get("operator_code"),
        "summary_area_m2g": summary.get("area"),
        "summary_area_err": summary.get("area_err"),
        "summary_slope": summary.get("slope"),
        "summary_intercept": summary.get("intercept"),
        "summary_c": summary.get("c"),
        "summary_qm": summary.get("qm"),
        "summary_r": summary.get("r"),
        "headline": headline,
        "bet_area_m2g": chosen["area"] if chosen else summary.get("area"),
        "ads_p": [p for p, _ in iso["ads"]],
        "ads_q": [q for _, q in iso["ads"]],
        "des_p": [p for p, _ in iso["des"]],
        "des_q": [q for _, q in iso["des"]],
        "checks": json.dumps(
            [{"group": g, "items": items} for g, _sub, items in result["groups"]],
            ensure_ascii=False,
        ),
        "qc": qc,
        "filenames": ", ".join(filenames or data.get("filenames") or []) or None,
    }
    values.update(fit_values("inst", result["instrument"]))
    values.update(fit_values("valid", result["valid"]))
    columns = list(values)
    placeholders = ", ".join(["%s"] * len(columns))
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            f"INSERT INTO tbl_bet_measurement ({', '.join(columns)}) "
            f"VALUES ({placeholders}) "
            "RETURNING measurement_id",
            [values[c] for c in columns],
        )
        measurement_id = cur.fetchone()[0]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return measurement_id


def save_single_value(material_id, area, evaluation, sample_name, source) -> int:
    """A BET value without an isotherm (e.g. from a supplier), stored as not
    checkable."""
    if area is None or area <= 0:
        raise BetError("Enter a BET surface area above 0 m²/g.")
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO tbl_bet_measurement (material_id, sample_name, evaluation, "
            "bet_area_m2g, headline, qc, reference_material, checks) "
            "VALUES (%s, %s, %s, %s, 'entered', 'none', %s, '[]') "
            "RETURNING measurement_id",
            (
                material_id,
                sample_name,
                evaluation if evaluation in EVALUATIONS else None,
                area,
                source,
            ),
        )
        measurement_id = cur.fetchone()[0]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return measurement_id


LIST_COLUMNS = (
    "measurement_id, sample_name, measured_at, imported_at, material_class, adsorbate, "
    "sample_mass_g, degas_temp_c, degas_time_h, headline, bet_area_m2g, qc, checks, "
    "inst_lo, inst_hi, inst_points, inst_area, inst_c, inst_r2, inst_slope, "
    "inst_intercept, "
    "valid_lo, valid_hi, valid_points, valid_area, valid_c, valid_r2, valid_slope, "
    "valid_intercept, summary_area_m2g, ads_p, ads_q, des_p, des_q"
)


def list_measurements(material_id: str) -> list:
    """The material's BET log, newest first."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT {LIST_COLUMNS} FROM tbl_bet_measurement WHERE material_id = %s "
            "ORDER BY COALESCE(measured_at, imported_at) DESC, measurement_id DESC",
            (material_id,),
        )
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    names = [c.strip() for c in LIST_COLUMNS.split(",")]
    out = []
    for row in rows:
        item = dict(zip(names, row, strict=True))
        prefix = "valid" if item["headline"] == "valid" else "inst"
        item["fit"] = {
            k: item.get(f"{prefix}_{k}")
            for k in ("lo", "hi", "points", "area", "c", "r2", "slope", "intercept")
        }
        item["other"] = None
        if item["headline"] == "valid" and item["inst_area"] is not None:
            item["other"] = (
                "Instrument fit",
                {
                    k: item.get(f"inst_{k}")
                    for k in ("lo", "hi", "points", "area", "c", "r2")
                },
            )
        elif item["headline"] == "instrument" and item["valid_area"] is not None:
            item["other"] = (
                "Valid range (not used)",
                {
                    k: item.get(f"valid_{k}")
                    for k in ("lo", "hi", "points", "area", "c", "r2")
                },
            )
        checks = item["checks"] or []
        item["annex_b"] = annex_b_score(checks)
        item["flags"] = [
            c["label"]
            for g in checks
            for c in g["items"]
            if c["state"] == "fail" and g["group"].startswith("BRAID")
        ]
        out.append(item)
    return out


def annex_b_score(groups):
    """(criteria met, criteria) of Annex B for the stored fit, or None."""
    items = [c for g in groups for c in g["items"] if c["ref"].startswith("Annex B")]
    if not items:
        return None
    return sum(1 for c in items if c["state"] == "pass"), len(items)


def latest_area(material_id: str):
    """The newest headline BET area of a material, for the overview tile."""
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT bet_area_m2g FROM tbl_bet_measurement WHERE material_id = %s "
            "ORDER BY COALESCE(measured_at, imported_at) DESC, measurement_id DESC "
            "LIMIT 1",
            (material_id,),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    return row[0] if row else None


def measurement_material(measurement_id: int):
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT material_id FROM tbl_bet_measurement WHERE measurement_id = %s",
            (measurement_id,),
        )
        row = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    return row[0] if row else None


def delete_measurement(measurement_id: int) -> bool:
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "DELETE FROM tbl_bet_measurement WHERE measurement_id = %s",
            (measurement_id,),
        )
        deleted = cur.rowcount > 0
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
    return deleted


def chart_series(items) -> dict:
    """{id: {...}} for static/js/bet.js: isotherm points and the fit ranges."""
    series = {}
    for item in items:
        ads = list(zip(item["ads_p"] or [], item["ads_q"] or [], strict=True))
        des = list(zip(item["des_p"] or [], item["des_q"] or [], strict=True))
        series[str(item["measurement_id"])] = series_entry(
            item["sample_name"] or "—",
            ads,
            des,
            item["fit"],
            item.get("inst_lo"),
            item.get("inst_hi"),
        )
    return series


def series_entry(label, ads, des, fit_used, inst_lo=None, inst_hi=None) -> dict:
    return {
        "label": label,
        "ads": [[p, q] for p, q in ads],
        "des": [[p, q] for p, q in des],
        "lo": fit_used.get("lo") if fit_used else None,
        "hi": fit_used.get("hi") if fit_used else None,
        "slope": fit_used.get("slope") if fit_used else None,
        "intercept": fit_used.get("intercept") if fit_used else None,
        "inst_lo": inst_lo,
        "inst_hi": inst_hi,
    }
