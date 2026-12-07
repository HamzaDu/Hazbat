"""Mesys page: upload a coating scan and see its uniformity summary
(templates/mesys.html).

GET  /mesys                          the page: upload form, scans, one scan's summary
POST /mesys                          save a scan against a coating (wet or dry)
GET  /api/mesys/coatings/{id}/scans  the scans of one coating
GET  /api/mesys/{scan_id}            one scan: summary and lane limits
GET  /api/mesys/{scan_id}/traverses  each traverse's position and averages

Reading the file and saving it are in services/mesys.py.
"""

from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.auth import get_allowed_projects, require_login
from core.templates import templates
from services.mesys import (
    GAUGES,
    MesysError,
    get_scan,
    get_traverse_averages,
    list_scans,
    save_scan,
    suggest_gauge,
    visible_coatings,
)

router = APIRouter()


def page_context(request: Request, **extra):
    """What mesys.html needs: the user's coatings and scans, and the chosen scan."""
    allowed = get_allowed_projects(request)
    selected = None
    raw = request.query_params.get("scan")
    if raw and raw.isdigit():
        selected = get_scan(int(raw), allowed)
    return {
        "coatings": visible_coatings(allowed),
        "scans": list_scans(allowed)[:100],
        "selected": selected,
        "saved": request.query_params.get("saved"),
        "form": {},
        "error": None,
        "warnings": [],
        **extra,
    }


@router.get("/mesys", response_class=HTMLResponse)
def mesys_page(request: Request):
    """The Mesys page: add a scan, pick one, see its summary."""
    redirect = require_login(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(request, "mesys.html", page_context(request))


@router.post("/mesys", response_class=HTMLResponse)
async def submit_mesys(
    request: Request,
    coating_id: Annotated[str, Form()],
    gauge: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
):
    """Check the form and save the scan. On success, go to its summary."""
    redirect = require_login(request)
    if redirect:
        return redirect

    form = {"coating_id": coating_id.strip(), "gauge": gauge.strip()}

    def fail(message):
        return templates.TemplateResponse(
            request,
            "mesys.html",
            page_context(request, error=message, form=form),
            status_code=400,
        )

    if file is None or not file.filename:
        return fail("Choose the Mesys file (.csv) to upload.")
    if not file.filename.lower().endswith(".csv"):
        return fail("The Mesys file must be a .csv file.")
    chosen = form["gauge"] or suggest_gauge(file.filename)
    if chosen not in GAUGES:
        return fail("Choose wet or dry; the file name has no station number.")

    try:
        saved = save_scan(
            form["coating_id"],
            chosen,
            file.filename,
            await file.read(),
            get_allowed_projects(request),
        )
    except MesysError as e:
        return fail(str(e))
    return RedirectResponse(f"/mesys?scan={saved['scan_id']}&saved=1", status_code=303)


@router.get("/api/mesys/coatings/{coating_id}/scans")
def api_coating_scans(request: Request, coating_id: str):
    """The scans of one coating that this user may see."""
    redirect = require_login(request)
    if redirect:
        return redirect
    return {
        "coating_id": coating_id,
        "scans": list_scans(get_allowed_projects(request), coating_id),
    }


@router.get("/api/mesys/{scan_id}")
def api_scan(request: Request, scan_id: int):
    """One scan: summary and lane limits."""
    redirect = require_login(request)
    if redirect:
        return redirect
    scan = get_scan(scan_id, get_allowed_projects(request))
    if not scan:
        return JSONResponse({"error": "Scan not found"}, status_code=404)
    return scan


@router.get("/api/mesys/{scan_id}/traverses")
def api_scan_traverses(request: Request, scan_id: int):
    """Each traverse's position and averages, with the start-up flag."""
    redirect = require_login(request)
    if redirect:
        return redirect
    rows = get_traverse_averages(scan_id, get_allowed_projects(request))
    if rows is None:
        return JSONResponse({"error": "Scan not found"}, status_code=404)
    return {"scan_id": scan_id, "traverses": rows}
