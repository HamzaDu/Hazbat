"""SEM preview images on the coating and material SEM tabs (services/sem.py,
routers/sem.py), and the cell card without its cycling chart. The preview tests need
no database; the page tests need the dev seed and remove what they add.

pytest -q tests/test_sem.py
"""

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from services.sem import SemError, detect_extension, make_preview
from tests.test_process import client, coating, needs_database  # noqa: F401
from tests.test_synthesis_page import TEST_MATERIAL, material  # noqa: F401


def image_bytes(fmt, mode="L", size=(40, 20)):
    out = BytesIO()
    Image.new(mode, size, 120).save(out, fmt)
    return out.getvalue()


# --- Files (no database) ------------------------------------------------------------


@pytest.mark.parametrize(("fmt", "ext"), [("PNG", ".png"), ("JPEG", ".jpg")])
def test_extension_comes_from_the_first_bytes(fmt, ext):
    assert detect_extension(image_bytes(fmt)) == ext


def test_tiff_is_recognised_and_previewed_as_png():
    data = image_bytes("TIFF", mode="I;16")
    assert detect_extension(data) == ".tif"
    preview = Image.open(BytesIO(make_preview(data)))
    assert preview.format == "PNG"
    assert preview.mode == "L"


def test_wide_images_are_shrunk_for_the_preview():
    preview = Image.open(BytesIO(make_preview(image_bytes("PNG", size=(4000, 100)))))
    assert preview.size == (1600, 40)


def test_other_files_are_rejected():
    with pytest.raises(SemError):
        detect_extension(b"%PDF-1.7 not an image")
    with pytest.raises(SemError):
        make_preview(b"\x89PNG\r\n\x1a\nbroken")


# --- Pages ------------------------------------------------------------------------


def upload(client, owner_type, owner_id, scale, kind, data, name="sem.png"):  # noqa: F811
    return client.post(
        f"/sem/{owner_type}/{owner_id}/upload",
        data={"scale": scale, "kind": kind},
        files={"file": (name, data, "application/octet-stream")},
    )


def image_ids(text):
    """The image IDs the SEM tab links to."""
    ids = set()
    for part in text.split('href="/sem/')[1:]:
        ids.add(int(part.split("/")[0]))
    return ids


@needs_database
def test_coating_sem_tab_add_replace_and_remove(client, coating):  # noqa: F811
    tab = f"/coatings/{coating}/details?tab=sem"
    text = client.get(tab).text
    assert text.count("+ Add photo") == 8  # 4 scales x raw and segmented
    assert "Raw images" in text and "Segmented images" in text

    response = upload(client, "coating", coating, "1", "raw", image_bytes("PNG"))
    assert response.status_code == 303
    assert response.headers["location"] == tab
    text = client.get(tab).text
    assert text.count("+ Add photo") == 7
    assert "Not yet segmented" in text
    (first,) = image_ids(text)

    preview = client.get(f"/sem/{first}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"
    assert client.get(f"/sem/{first}/download").status_code == 200

    # replacing keeps one image in the slot and removes the old files
    upload(client, "coating", coating, "1", "raw", image_bytes("JPEG"), "b.jpg")
    (second,) = image_ids(client.get(tab).text)
    assert second != first
    assert client.get(f"/sem/{first}/preview").status_code == 404

    overview = client.get(f"/coatings/{coating}/details").text
    assert "1 image" in overview

    assert client.post(f"/sem/{second}/delete").status_code == 303
    assert client.get(tab).text.count("+ Add photo") == 8


@needs_database
def test_material_sem_tab_is_separate_from_coatings(client, material):  # noqa: F811
    tab = f"/materials/{TEST_MATERIAL}/details?tab=sem"
    response = upload(
        client, "material", TEST_MATERIAL, "10", "segmented", image_bytes("PNG")
    )
    assert response.status_code == 303
    text = client.get(tab).text
    (image_id,) = image_ids(text)
    assert client.post(f"/sem/{image_id}/delete").status_code == 303


@needs_database
def test_bad_uploads_go_back_with_a_message(client, coating):  # noqa: F811
    response = upload(client, "coating", coating, "1", "raw", b"not an image")
    assert response.status_code == 303
    assert "sem_error=" in response.headers["location"]
    text = client.get(response.headers["location"]).text
    assert "Upload a .tif, .png or .jpg image." in text
    response = upload(client, "coating", coating, "2", "raw", image_bytes("PNG"))
    assert "sem_error=" in response.headers["location"]


@needs_database
def test_unknown_owner_or_image_is_not_found(client, coating):  # noqa: F811
    assert (
        upload(client, "slp", coating, "1", "raw", image_bytes("PNG")).status_code
        == 404
    )
    assert (
        upload(client, "material", coating, "1", "raw", image_bytes("PNG")).status_code
        == 404
    )
    assert client.get("/sem/999999/preview").status_code == 404
    assert client.post("/sem/999999/delete").status_code == 404


@needs_database
def test_cell_card_has_no_cycling_chart(client):  # noqa: F811
    response = client.get("/card/CAT-NMC-001-C001-SLP-01")
    if response.status_code == 404:
        pytest.skip("dev seed cell not found")
    assert "cyclingChart" not in response.text
    assert "/api/cycling/" not in response.text


def test_no_sem_folder_is_left_for_deleted_images():
    folder = Path("uploads/sem")
    if folder.exists():
        assert all(any(f.iterdir()) for f in folder.iterdir())
