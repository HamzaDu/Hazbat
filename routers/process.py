"""Drying, calendering and porosity of a coating.

GET  /coatings/{id}/process          the page (process.html)
POST /coatings/{id}/foil             choose the foil
POST /coatings/{id}/drying           add a drying record
POST /coatings/{id}/calendering      add a calendering pass
POST /process/{kind}/{record_id}/delete   remove one (kind: drying or calendering)

Checks, calculations and database work are in services/process.py.
"""

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from core.auth import current_user, get_allowed_projects, require_login
from core.templates import templates
from services.process import (
    RECORD_TABLES,
    ProcessError,
    add_calendering,
    add_drying,
    build_process,
    delete_record,
    record_coating,
    set_foil,
)
from services.records import detect_record_type, record_visible

router = APIRouter()


def coating_allowed(request: Request, coating_id: str) -> bool:
    """True if this is a coating ID this user may see."""
    if detect_record_type(coating_id) != "coating":
        return False
    return record_visible(coating_id, get_allowed_projects(request))


def render_page(request: Request, coating_id: str, error=None, success=None):
    page = build_process(coating_id)
    if not page:
        return HTMLResponse("Coating not found.", status_code=404)
    page["error"] = error
    page["success"] = success
    page["full_name"] = current_user(request).get("full_name")
    return templates.TemplateResponse(request, "process.html", page)


@router.get("/coatings/{coating_id}/process", response_class=HTMLResponse)
def process_page(request: Request, coating_id: str):
    """A coating's foil, drying and calendering, with density and porosity."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not coating_allowed(request, coating_id):
        return HTMLResponse("Coating not found.", status_code=404)
    return render_page(request, coating_id)


@router.post("/coatings/{coating_id}/foil", response_class=HTMLResponse)
def choose_foil(request: Request, coating_id: str, foil_id: str = Form("")):
    """Set the foil the coating is on (blank clears it)."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not coating_allowed(request, coating_id):
        return HTMLResponse("Coating not found.", status_code=404)
    try:
        set_foil(coating_id, foil_id.strip() or None)
    except ProcessError as e:
        return render_page(request, coating_id, error=str(e))
    return RedirectResponse(f"/coatings/{coating_id}/process", status_code=303)


@router.post("/coatings/{coating_id}/drying", response_class=HTMLResponse)
async def add_drying_record(request: Request, coating_id: str):
    """Add a drying record from the form."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not coating_allowed(request, coating_id):
        return HTMLResponse("Coating not found.", status_code=404)
    form = dict(await request.form())
    try:
        add_drying(coating_id, form)
    except ProcessError as e:
        return render_page(request, coating_id, error=str(e))
    return RedirectResponse(f"/coatings/{coating_id}/process", status_code=303)


@router.post("/coatings/{coating_id}/calendering", response_class=HTMLResponse)
async def add_calendering_pass(request: Request, coating_id: str):
    """Add a calendering pass from the form."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not coating_allowed(request, coating_id):
        return HTMLResponse("Coating not found.", status_code=404)
    form = dict(await request.form())
    try:
        add_calendering(coating_id, form)
    except ProcessError as e:
        return render_page(request, coating_id, error=str(e))
    return RedirectResponse(f"/coatings/{coating_id}/process", status_code=303)


@router.post("/process/{kind}/{record_id}/delete", response_class=HTMLResponse)
def delete_process_record(request: Request, kind: str, record_id: int):
    """Remove one drying record or calendering pass."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if kind not in RECORD_TABLES:
        return HTMLResponse("Not found.", status_code=404)
    coating_id = record_coating(kind, record_id)
    if not coating_id or not coating_allowed(request, coating_id):
        return HTMLResponse("Not found.", status_code=404)
    delete_record(kind, record_id)
    return RedirectResponse(f"/coatings/{coating_id}/process", status_code=303)
