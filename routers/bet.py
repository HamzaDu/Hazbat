"""A material's BET tab: import Micromeritics exports in three steps, and the log.

POST /bet/material/{id}/upload          step 1: read the files, go to step 2
GET  /materials/{id}/details?tab=bet&bet_import=<token>&bet_step=2|3&d_<name>=<value>
                                        steps 2 and 3 (bet_context, via synthesis.py)
POST /bet/material/{id}/import/{token}  step 3: store the measurement
POST /bet/material/{id}/single          a BET value with no isotherm (not checkable)
POST /bet/{measurement_id}/delete       remove a measurement

Reading, fitting, checking and storing are in services/bet.py.
"""

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from core.auth import current_user, get_allowed_projects, require_login
from services.bet import (
    ADSORBATES,
    CLASSES,
    DEGAS_MODES,
    DETAILS,
    EVALUATIONS,
    MAX_BET_BYTES,
    METHODS,
    P0_SOURCES,
    QC_LABELS,
    REQUIRED_DETAILS,
    SUMMARY_FIELDS,
    BetError,
    chart_series,
    class_from_chemistry,
    delete_measurement,
    details_from_form,
    details_query,
    drop_pending,
    evaluate,
    list_measurements,
    load_pending,
    measurement_material,
    missing_details,
    number,
    save_measurement,
    save_pending,
    save_single_value,
    series_entry,
)
from services.forms import record_exists
from services.records import detect_record_type, record_visible

router = APIRouter()

KEY_SUMMARY = ("area", "c", "qm", "slope", "intercept", "r")


def material_visible(request: Request, material_id: str) -> bool:
    if detect_record_type(material_id) != "material":
        return False
    if not record_visible(material_id, get_allowed_projects(request)):
        return False
    return record_exists("tbl_materials", "material_id", material_id)


def user_key(request: Request) -> str:
    """Who a waiting import belongs to: the user ID only, never a name."""
    return str(current_user(request).get("user_id") or "")


def bet_tab(material_id: str, **params) -> RedirectResponse:
    query = {"tab": "bet"}
    query.update({k: v for k, v in params.items() if v not in (None, "")})
    return RedirectResponse(
        f"/materials/{quote(material_id)}/details?{urlencode(query)}", status_code=303
    )


def import_context(request: Request, material_id: str, chemistry: str) -> dict:
    """Steps 2 and 3 of an import, or an empty dict when no import is under way."""
    token = request.query_params.get("bet_import", "")
    if not token:
        return {}
    data = load_pending(token, material_id, user_key(request))
    if not data:
        return {"bet_error": "That import has expired. Choose the files again."}
    params = dict(request.query_params)
    if "d_material_class" not in params:
        params["d_material_class"] = class_from_chemistry(chemistry)
    details = details_from_form(params, data)
    if "d_degas_temp_c" not in params:
        details["degas_temp_c"] = float(CLASSES[details["material_class"]][3])
    missing = missing_details(details)
    step = 3 if request.query_params.get("bet_step") == "3" and not missing else 2
    summary = data["summary"] or {}
    context = {
        "bet_token": token,
        "bet_step": step,
        "bet_files": data.get("filenames") or [],
        "bet_iso": data["isotherm"],
        "bet_summary": summary,
        "bet_summary_keys": [k for k in KEY_SUMMARY if summary.get(k) is not None],
        "bet_details": details,
        "bet_missing": missing if request.query_params.get("bet_step") == "3" else [],
        "bet_details_query": urlencode(details_query(details)),
    }
    result = evaluate(data, details)
    context["bet_result"] = result
    if step == 3:
        main = result["main"]
        context["bet_new_series"] = series_entry(
            details.get("sample_name") or "New sample",
            data["isotherm"]["ads"],
            data["isotherm"]["des"],
            main,
            main["lo"] if main else None,
            main["hi"] if main else None,
        )
        if result["valid"]:
            context["bet_new_series"]["valid_lo"] = result["valid"]["lo"]
            context["bet_new_series"]["valid_hi"] = result["valid"]["hi"]
    return context


def bet_context(material_id: str, request: Request, chemistry: str = "") -> dict:
    """What the BET tab (_bet.html) needs."""
    items = list_measurements(material_id)
    context = {
        "bet_items": items,
        "bet_series": chart_series(items),
        "bet_qc_labels": QC_LABELS,
        "bet_classes": CLASSES,
        "bet_adsorbates": ADSORBATES,
        "bet_methods": METHODS,
        "bet_evaluations": EVALUATIONS,
        "bet_degas_modes": DEGAS_MODES,
        "bet_p0_sources": P0_SOURCES,
        "bet_detail_labels": DETAILS,
        "bet_required": REQUIRED_DETAILS,
        "bet_summary_fields": SUMMARY_FIELDS,
        "bet_step": 1,
        "bet_error": request.query_params.get("bet_error", "")[:200],
        "bet_saved": request.query_params.get("bet_saved", "")[:20],
    }
    context.update(import_context(request, material_id, chemistry))
    return context


@router.post("/bet/material/{material_id}/upload", response_class=HTMLResponse)
async def upload_bet(request: Request, material_id: str):
    """Step 1: read the summary and isotherm files and go to step 2."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    form = await request.form()
    files = []
    for item in form.getlist("files"):
        if isinstance(item, UploadFile) or hasattr(item, "read"):
            data = await item.read(MAX_BET_BYTES + 1)
            files.append((item.filename or "", data))
    if not files:
        return bet_tab(
            material_id, bet_error="Choose the summary and isotherm exports."
        )
    try:
        token = await run_in_threadpool(
            save_pending, material_id, user_key(request), files
        )
    except BetError as e:
        return bet_tab(material_id, bet_error=str(e))
    return bet_tab(material_id, bet_import=token, bet_step="2")


@router.post("/bet/material/{material_id}/import/{token}", response_class=HTMLResponse)
async def import_bet(request: Request, material_id: str, token: str):
    """Step 3: store the measurement with the chosen headline fit."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    form = await request.form()
    data = load_pending(token, material_id, user_key(request))
    if not data:
        return bet_tab(
            material_id, bet_error="That import has expired. Choose the files again."
        )
    details = details_from_form(form, data)
    headline = "valid" if form.get("headline") == "valid" else "instrument"
    try:
        await run_in_threadpool(save_measurement, material_id, data, details, headline)
    except BetError as e:
        query = {
            "tab": "bet",
            "bet_import": token,
            "bet_step": "2",
            "bet_error": str(e),
        }
        query.update(details_query(details))
        url = f"/materials/{quote(material_id)}/details?{urlencode(query)}"
        return RedirectResponse(url, status_code=303)
    drop_pending(token)
    return bet_tab(material_id, bet_saved="1")


@router.post("/bet/material/{material_id}/single", response_class=HTMLResponse)
async def single_bet(request: Request, material_id: str):
    """A BET value with no isotherm, e.g. from a supplier; logged as not checkable."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    form = await request.form()
    try:
        save_single_value(
            material_id,
            number(form.get("area")),
            form.get("evaluation") or "",
            (form.get("sample_name") or "").strip()[:120] or None,
            (form.get("source") or "").strip()[:120] or None,
        )
    except BetError as e:
        return bet_tab(material_id, bet_error=str(e))
    return bet_tab(material_id, bet_saved="1")


@router.post("/bet/{measurement_id}/delete", response_class=HTMLResponse)
def delete_bet(request: Request, measurement_id: int):
    redirect = require_login(request)
    if redirect:
        return redirect
    material_id = measurement_material(measurement_id)
    if not material_id or not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    delete_measurement(measurement_id)
    return bet_tab(material_id)
