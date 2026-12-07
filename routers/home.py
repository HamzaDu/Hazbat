"""Home page."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from core.auth import get_allowed_projects, require_login
from core.db import get_connection
from core.templates import templates
from services.account import has_users
from services.overview import build_overview

router = APIRouter()


def render_overview(request: Request, project: str):
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        data = build_overview(cur, get_allowed_projects(request), project or None)
    finally:
        cur.close()
        conn.close()
    return templates.TemplateResponse(request, "overview.html", {"o": data})


@router.get("/", response_class=HTMLResponse)
def home(request: Request, project: str = ""):
    """Overview, or the setup page if there are no users yet."""
    if not has_users():
        return templates.TemplateResponse(request, "unsetup.html")
    redirect = require_login(request)
    if redirect:
        return redirect
    return render_overview(request, project)


@router.get("/overview", response_class=HTMLResponse)
def overview(request: Request, project: str = ""):
    """Same page as the home page."""
    redirect = require_login(request)
    if redirect:
        return redirect
    return render_overview(request, project)


@router.get("/statistics", response_class=HTMLResponse)
def statistics(request: Request):
    """The previous home page: record counts, charts and the traceability graph."""
    redirect = require_login(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(request, "home.html")
