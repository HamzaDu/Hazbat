"""A material's PSD tab: import Mastersizer files in three steps, and the sample log.

POST /psd/material/{id}/upload          step 1: keep the .xlsx, go to step 2
GET  /materials/{id}/details?tab=psd&psd_import=<token>&psd_step=2|3&m_<field>=<col>
                                        steps 2 and 3 (psd_context, via synthesis.py)
POST /psd/material/{id}/import/{token}  step 3: store the samples (both checks ticked)
POST /psd/{measurement_id}/delete       remove a sample and its runs

Reading, matching and storing are in services/psd.py.
"""

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from core.auth import current_user, get_allowed_projects, require_login
from services.forms import record_exists
from services.psd import (
    FIELDS,
    KEY_FIELDS,
    LIMITS,
    MAX_PSD_BYTES,
    QC_LABELS,
    PsdError,
    build_samples,
    chart_series,
    delete_sample,
    drop_pending,
    list_samples,
    load_pending,
    mappable_columns,
    mapping_from_form,
    sample_material,
    save_pending,
    save_samples,
)
from services.records import detect_record_type, record_visible

router = APIRouter()


def material_visible(request: Request, material_id: str) -> bool:
    if detect_record_type(material_id) != "material":
        return False
    if not record_visible(material_id, get_allowed_projects(request)):
        return False
    return record_exists("tbl_materials", "material_id", material_id)


def user_key(request: Request) -> str:
    """Who a waiting file belongs to: the user ID only, never a name."""
    return str(current_user(request).get("user_id") or "")


def psd_tab(material_id: str, **params) -> RedirectResponse:
    query = {"tab": "psd"}
    query.update({k: v for k, v in params.items() if v not in (None, "")})
    return RedirectResponse(
        f"/materials/{quote(material_id)}/details?{urlencode(query)}", status_code=303
    )


def mapping_query(mapping: dict) -> str:
    """The matches as m_<field>=<column> query parameters."""
    pairs = {f"m_{k}": ("" if v is None else v) for k, v in mapping.items()}
    return urlencode(pairs)


def import_context(request: Request, material_id: str) -> dict:
    """Steps 2 and 3 of an import, or an empty dict when no import is under way."""
    token = request.query_params.get("psd_import", "")
    if not token:
        return {}
    try:
        pending = load_pending(token, material_id, user_key(request))
    except PsdError as e:
        return {"psd_error": str(e)}
    if not pending:
        return {"psd_error": "That import has expired. Choose the file again."}
    sheet, filename = pending
    mapping = mapping_from_form(sheet, request.query_params)
    samples = build_samples(sheet, mapping)
    step = 3 if request.query_params.get("psd_step") == "3" else 2
    first = sheet["rows"][0]
    columns = mappable_columns(sheet)
    preview = {str(i): str(first[i]) if first[i] is not None else "" for i in columns}
    other = [k for k in FIELDS if k not in KEY_FIELDS]
    checks = [s["variability"] for s in samples if s["variability"]]
    auto_checked = bool(checks) and all(c["iso13320"] and c["usp429"] for c in checks)
    return {
        "psd_token": token,
        "psd_step": step,
        "psd_filename": filename,
        "psd_record_count": len(sheet["rows"]),
        "psd_bin_count": len(sheet["sizes"]),
        "psd_columns": columns,
        "psd_mapping": mapping,
        "psd_mapping_query": mapping_query(mapping),
        "psd_preview": preview,
        "psd_other_fields": other,
        "psd_other_matched": sum(1 for k in other if mapping[k] is not None),
        "psd_samples_new": samples,
        "psd_checks": checks,
        "psd_auto_checked": auto_checked,
        "psd_new_series": chart_series_new(samples),
    }


def chart_series_new(samples: list) -> dict:
    """Chart data for the samples about to be imported (not yet stored)."""
    series = {}
    for n, sample in enumerate(samples):
        series[f"new{n}"] = {
            "label": sample["name"],
            "sizes": sample["sizes_um"],
            "freq": sample["frequency_pct"],
            "d10": sample["d10_um"],
            "d50": sample["d50_um"],
            "d90": sample["d90_um"],
            "modes": sample["mode_count"],
            "qc": sample["qc"],
        }
    return series


def psd_context(material_id: str, request: Request) -> dict:
    """What the PSD tab (_psd.html) needs."""
    samples = list_samples(material_id)
    context = {
        "psd_fields": FIELDS,
        "psd_key_fields": KEY_FIELDS,
        "psd_limits": LIMITS,
        "psd_qc_labels": QC_LABELS,
        "psd_samples": samples,
        "psd_series": chart_series(samples),
        "psd_step": 1,
        "psd_error": request.query_params.get("psd_error", "")[:200],
        "psd_saved": request.query_params.get("psd_saved", "")[:5],
    }
    context.update(import_context(request, material_id))
    return context


@router.post("/psd/material/{material_id}/upload", response_class=HTMLResponse)
async def upload_psd(
    request: Request, material_id: str, file: UploadFile | None = None
):
    """Step 1: check the file, keep it and go to the matching step."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    data = await file.read(MAX_PSD_BYTES + 1) if file else b""
    filename = file.filename if file else ""
    if not (filename or "").lower().endswith(".xlsx"):
        return psd_tab(
            material_id, psd_error="Upload the Mastersizer export as an .xlsx file."
        )
    try:
        token = await run_in_threadpool(
            save_pending, material_id, user_key(request), filename, data
        )
    except PsdError as e:
        return psd_tab(material_id, psd_error=str(e))
    return psd_tab(material_id, psd_import=token, psd_step="2")


@router.post("/psd/material/{material_id}/import/{token}", response_class=HTMLResponse)
async def import_psd(request: Request, material_id: str, token: str):
    """Step 3: store the samples with the matches from step 2."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    form = await request.form()
    try:
        pending = load_pending(token, material_id, user_key(request))
    except PsdError as e:
        return psd_tab(material_id, psd_error=str(e))
    if not pending:
        return psd_tab(
            material_id, psd_error="That import has expired. Choose the file again."
        )
    sheet, filename = pending
    mapping = mapping_from_form(sheet, form)
    samples = build_samples(sheet, mapping)
    try:
        count = save_samples(
            material_id,
            samples,
            filename,
            form.get("iso13320") == "on",
            form.get("usp429") == "on",
        )
    except PsdError as e:
        query = urlencode({"tab": "psd", "psd_import": token, "psd_step": "3"})
        query += "&" + mapping_query(mapping) + "&" + urlencode({"psd_error": str(e)})
        url = f"/materials/{quote(material_id)}/details?{query}"
        return RedirectResponse(url, status_code=303)
    drop_pending(token)
    return psd_tab(material_id, psd_saved=str(count))


@router.post("/psd/{measurement_id}/delete", response_class=HTMLResponse)
def delete_psd(request: Request, measurement_id: int):
    redirect = require_login(request)
    if redirect:
        return redirect
    material_id = sample_material(measurement_id)
    if not material_id or not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    delete_sample(measurement_id)
    return psd_tab(material_id)
