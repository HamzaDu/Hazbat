"""Drying, calendering and porosity of a coating, and the coating's tabbed detail page.

GET  /process                        every coating's mixing, drying and calendering
GET  /process/dataset.csv            the same as a CSV
GET  /api/process/model              train a model on those rows (target, project)
POST /api/process/predict            what the model expects for a planned process
GET  /coatings/{id}/details?tab=...  one coating's detail page (coating_details.html)
GET  /coatings/{id}/process          its drying and calendering tab (process.html)
POST /coatings/{id}/foil             choose the foil
POST /coatings/{id}/drying           add a drying record
POST /coatings/{id}/calendering      add a calendering pass
POST /process/{kind}/{record_id}/delete   remove one (kind: drying or calendering)

Checks, calculations and database work are in services/process.py.
"""

from typing import Annotated

from fastapi import APIRouter, Body, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core.auth import current_user, get_allowed_projects, require_login
from core.db import get_connection
from core.templates import templates
from routers.sem import sem_context
from services.overview import visible_projects
from services.process import (
    DETAIL_TABS,
    IMPORT_NOTES,
    PLANNED_FIELDS,
    RECORD_TABLES,
    ProcessError,
    add_calendering,
    add_drying,
    build_details,
    build_process,
    delete_record,
    record_coating,
    set_foil,
)
from services.process_dataset import (
    COLUMNS,
    REQUIRED,
    build_dataset,
    stage_counts,
    to_csv,
)
from services.process_model import ModelError, predict, train_and_score
from services.records import detect_record_type, record_visible

router = APIRouter()


def coating_allowed(request: Request, coating_id: str) -> bool:
    """True if this is a coating ID this user may see."""
    if detect_record_type(coating_id) != "coating":
        return False
    return record_visible(coating_id, get_allowed_projects(request))


def chosen_project(request: Request, project: str):
    """The project filter, or None if blank or not one this user may see."""
    allowed = get_allowed_projects(request)
    if project and project in visible_projects_for(allowed):
        return project
    return None


def visible_projects_for(allowed):
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        return visible_projects(cur, allowed)
    finally:
        cur.close()
        conn.close()


def render_page(request: Request, coating_id: str, error=None, success=None):
    page = build_process(coating_id)
    if not page:
        return HTMLResponse("Coating not found.", status_code=404)
    page["error"] = error
    page["success"] = success
    page["full_name"] = current_user(request).get("full_name")
    page["tabs"] = DETAIL_TABS
    page["tab"] = "drying"
    return templates.TemplateResponse(request, "process.html", page)


@router.get("/process", response_class=HTMLResponse)
def process_overview(request: Request, project: str = ""):
    """Mixing, drying and calendering of every coating the user may see, with
    a download for training models.
    """
    redirect = require_login(request)
    if redirect:
        return redirect
    allowed = get_allowed_projects(request)
    project = chosen_project(request, project)
    rows = build_dataset(allowed, project)
    return templates.TemplateResponse(
        request,
        "process_dataset.html",
        {
            "rows": rows,
            "project": project,
            "projects": visible_projects_for(allowed),
            "counts": stage_counts(rows),
            "required": REQUIRED,
            "columns": COLUMNS,
        },
    )


@router.get("/process/dataset.csv")
def process_dataset_csv(request: Request, project: str = ""):
    """The same rows as a CSV file. Empty cells were not recorded."""
    redirect = require_login(request)
    if redirect:
        return redirect
    rows = build_dataset(
        get_allowed_projects(request), chosen_project(request, project)
    )
    return Response(
        to_csv(rows),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="hazbat_process_dataset.csv"'
        },
    )


@router.get("/api/process/model")
def process_model(request: Request, target: str = "porosity_pct", project: str = ""):
    """Train a model on the coatings this user may see and score it."""
    redirect = require_login(request)
    if redirect:
        return redirect
    rows = build_dataset(
        get_allowed_projects(request), chosen_project(request, project)
    )
    try:
        return train_and_score(rows, target)
    except ModelError as e:
        return JSONResponse({"error": str(e)}, status_code=422)


@router.post("/api/process/predict")
def process_predict(request: Request, body: Annotated[dict, Body()]):
    """The model's expectation for a planned process: {target, project, inputs}."""
    redirect = require_login(request)
    if redirect:
        return redirect
    inputs = body.get("inputs")
    if not isinstance(inputs, dict):
        return JSONResponse({"error": "Send the settings as inputs."}, status_code=422)
    project = chosen_project(request, str(body.get("project") or ""))
    rows = build_dataset(get_allowed_projects(request), project)
    try:
        return predict(rows, str(body.get("target") or ""), inputs)
    except ModelError as e:
        return JSONResponse({"error": str(e)}, status_code=422)


@router.get("/coatings/{coating_id}/details", response_class=HTMLResponse)
def details_page(request: Request, coating_id: str, tab: str = "overview"):
    """A coating's detail page, one tab at a time. The drying and calendering
    tab is the process page; an unknown tab shows the overview.
    """
    redirect = require_login(request)
    if redirect:
        return redirect
    if not coating_allowed(request, coating_id):
        return HTMLResponse("Coating not found.", status_code=404)
    if tab == "drying":
        return RedirectResponse(f"/coatings/{coating_id}/process", status_code=303)
    if tab not in DETAIL_TABS:
        tab = "overview"
    page = build_details(coating_id)
    if not page:
        return HTMLResponse("Coating not found.", status_code=404)
    page["tabs"] = DETAIL_TABS
    page["tab"] = tab
    page["planned"] = PLANNED_FIELDS.get(tab)
    page["import_note"] = IMPORT_NOTES.get(tab)
    page.update(sem_context("coating", coating_id, request))
    return templates.TemplateResponse(request, "coating_details.html", page)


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
