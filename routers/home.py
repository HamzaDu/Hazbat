"""Home page."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from core.auth import get_allowed_projects, require_login
from core.db import get_connection
from core.templates import templates
from services.account import has_users
from services.overview import build_overview

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    """Home page, or the setup page if there are no users yet."""
    if not has_users():
        return templates.TemplateResponse(request, "unsetup.html")
    redirect = require_login(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(request, "home.html")


@router.get("/overview", response_class=HTMLResponse)
def overview(request: Request, project: str = ""):
    """Overview: the route from material to cell for the projects the user can see."""
    redirect = require_login(request)
    if redirect:
        return redirect
    conn = get_connection(read_only=True)
    cur = conn.cursor()
    try:
        data = build_overview(cur, get_allowed_projects(request), project or None)
    finally:
        cur.close()
        conn.close()
    return templates.TemplateResponse(request, "overview.html", {"o": data})
