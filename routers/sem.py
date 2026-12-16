"""SEM preview images on the coating and material SEM tabs.

POST /sem/{coating|material}/{id}/upload   add or replace an image (scale, kind, file)
GET  /sem/{image_id}/preview        the PNG the page shows
GET  /sem/{image_id}/download       the original file
POST /sem/{image_id}/delete         remove an image

Checks and file handling are in services/sem.py.
"""

from urllib.parse import quote

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from core.auth import current_user, get_allowed_projects, require_login
from services.records import detect_record_type, record_visible
from services.sem import (
    KINDS,
    MAX_SEM_BYTES,
    OWNER_COLUMNS,
    SCALES,
    SemError,
    delete_image,
    get_image,
    list_images,
    media_type,
    save_image,
)

router = APIRouter()


def owner_visible(request: Request, owner_type: str, owner_id: str) -> bool:
    """True if this is a coating or material ID of that type this user may see."""
    if owner_type not in OWNER_COLUMNS:
        return False
    if detect_record_type(owner_id) != owner_type:
        return False
    return record_visible(owner_id, get_allowed_projects(request))


def sem_tab(owner_type: str, owner_id: str, error: str = "") -> RedirectResponse:
    url = f"/{owner_type}s/{quote(owner_id)}/details?tab=sem"
    if error:
        url += "&sem_error=" + quote(error)
    return RedirectResponse(url, status_code=303)


def sem_context(owner_type: str, owner_id: str, request: Request) -> dict:
    """What the SEM tab (_sem_series.html) needs."""
    return {
        "owner_type": owner_type,
        "owner_id": owner_id,
        "sem_images": list_images(owner_type, owner_id),
        "sem_scales": SCALES,
        "sem_kinds": KINDS,
        "sem_error": request.query_params.get("sem_error", "")[:200],
    }


def visible_image(request: Request, image_id: int):
    """The image if it exists and this user may see its record, else None."""
    image = get_image(image_id)
    if not image:
        return None
    if not owner_visible(request, image["owner_type"], image["owner_id"]):
        return None
    return image


@router.post("/sem/{owner_type}/{owner_id}/upload", response_class=HTMLResponse)
async def upload_sem(
    request: Request,
    owner_type: str,
    owner_id: str,
    scale: str = Form(""),
    kind: str = Form(""),
    file: UploadFile | None = None,
):
    """Add or replace the image in one slot, then go back to the SEM tab."""
    redirect = require_login(request)
    if redirect:
        return redirect
    if not owner_visible(request, owner_type, owner_id):
        return HTMLResponse("Not found.", status_code=404)
    data = await file.read(MAX_SEM_BYTES + 1) if file else b""
    try:
        await run_in_threadpool(
            save_image,
            owner_type,
            owner_id,
            scale,
            kind,
            file.filename if file else None,
            data,
            current_user(request).get("full_name"),
        )
    except SemError as e:
        return sem_tab(owner_type, owner_id, str(e))
    return sem_tab(owner_type, owner_id)


@router.get("/sem/{image_id}/preview")
def preview_sem(request: Request, image_id: int):
    redirect = require_login(request)
    if redirect:
        return redirect
    image = visible_image(request, image_id)
    if not image:
        return HTMLResponse("Not found.", status_code=404)
    return FileResponse(
        image["preview_path"],
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/sem/{image_id}/download")
def download_sem(request: Request, image_id: int):
    redirect = require_login(request)
    if redirect:
        return redirect
    image = visible_image(request, image_id)
    if not image:
        return HTMLResponse("Not found.", status_code=404)
    return FileResponse(
        image["file_path"],
        media_type=media_type(image),
        filename=image["filename"],
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/sem/{image_id}/delete", response_class=HTMLResponse)
def delete_sem(request: Request, image_id: int):
    redirect = require_login(request)
    if redirect:
        return redirect
    image = visible_image(request, image_id)
    if not image:
        return HTMLResponse("Not found.", status_code=404)
    delete_image(image)
    return sem_tab(image["owner_type"], image["owner_id"])
