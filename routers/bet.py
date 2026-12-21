"""A material's BET / Porosity tab: import one Micromeritics workbook in two steps.

POST /bet/material/{id}/upload          step 1: read the workbook, go to step 2
GET  /materials/{id}/details?tab=bet&bet_import=<token>
                                        step 2: check the values and graphs
                                        (bet_context, via synthesis.py)
POST /bet/material/{id}/import/{token}  store the result, replacing any earlier one
POST /bet/material/{id}/method          switch the stored porosity range
POST /bet/material/{id}/delete          remove the stored result

Reading and storing are in services/bet.py.
"""

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from core.auth import current_user, get_allowed_projects, require_login
from services.bet import (
    MAX_BET_BYTES,
    PORE_METHODS,
    BetError,
    chart_data,
    chosen_range,
    delete_result,
    drop_pending,
    get_result,
    load_pending,
    pore_method,
    save_pending,
    save_result,
    set_pore_method,
)
from services.forms import record_exists
from services.records import detect_record_type, record_visible

router = APIRouter()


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


def bet_context(material_id: str, request: Request) -> dict:
    """What the BET / Porosity tab (_bet.html) and the overview need."""
    record = get_result(material_id)
    context = {
        "bet_record": record,
        "bet_methods": PORE_METHODS,
        "bet_import": None,
        "bet_error": request.query_params.get("bet_error", "")[:200],
        "bet_saved": request.query_params.get("bet_saved", "")[:20],
    }
    if record:
        context["bet_chart"] = chart_data(record)
    token = request.query_params.get("bet_import", "")
    if token:
        data = load_pending(token, material_id, user_key(request))
        if data:
            method = pore_method(request.query_params.get("bet_method"))
            context.update(
                {
                    "bet_import": data,
                    "bet_token": token,
                    "bet_method": method,
                    "bet_range": chosen_range(data, method),
                    "bet_chart": chart_data(data),
                }
            )
        else:
            context["bet_error"] = "That import has expired. Choose the workbook again."
    return context


def denied(request: Request, material_id: str):
    redirect = require_login(request)
    if redirect:
        return redirect
    if not material_visible(request, material_id):
        return HTMLResponse("Not found.", status_code=404)
    return None


@router.post("/bet/material/{material_id}/upload", response_class=HTMLResponse)
async def upload_bet(request: Request, material_id: str):
    """Step 1: read the workbook and go to step 2."""
    stop = denied(request, material_id)
    if stop:
        return stop
    form = await request.form()
    item = form.get("file")
    if not (isinstance(item, UploadFile) or hasattr(item, "read")):
        return bet_tab(material_id, bet_error="Choose the MicroActive workbook.")
    data = await item.read(MAX_BET_BYTES + 1)
    try:
        token = await run_in_threadpool(
            save_pending, material_id, user_key(request), item.filename or "", data
        )
    except BetError as e:
        return bet_tab(material_id, bet_error=str(e))
    return bet_tab(material_id, bet_import=token)


@router.post("/bet/material/{material_id}/import/{token}", response_class=HTMLResponse)
async def import_bet(request: Request, material_id: str, token: str):
    """Step 2: store the result, replacing any earlier one."""
    stop = denied(request, material_id)
    if stop:
        return stop
    form = await request.form()
    data = load_pending(token, material_id, user_key(request))
    if not data:
        return bet_tab(
            material_id, bet_error="That import has expired. Choose the workbook again."
        )
    await run_in_threadpool(save_result, material_id, data, form.get("pore_method"))
    drop_pending(token)
    return bet_tab(material_id, bet_saved="1")


@router.post("/bet/material/{material_id}/method", response_class=HTMLResponse)
async def method_bet(request: Request, material_id: str):
    stop = denied(request, material_id)
    if stop:
        return stop
    form = await request.form()
    set_pore_method(material_id, form.get("pore_method"))
    return bet_tab(material_id)


@router.post("/bet/material/{material_id}/delete", response_class=HTMLResponse)
def delete_bet(request: Request, material_id: str):
    stop = denied(request, material_id)
    if stop:
        return stop
    delete_result(material_id)
    return bet_tab(material_id)
