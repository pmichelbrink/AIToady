import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import thumbnails

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)


def _png(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _pdf() -> bytes:
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(612, 792)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


PHOTO = _png(1200, 800)
PDF = _pdf()
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
DOCX = b"PK\x03\x04 not really a docx"


@pytest.fixture
def mail(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        messages = []
        for i, (name, data) in enumerate([("photo.png", PHOTO), ("scan.pdf", PDF), ("logo.svg", SVG),
                                          ("letter.docx", DOCX)]):
            msg = make_message(f"<{i}@x>", f"File {name}", "See attached.",
                               date=f"Mon, 0{i + 1} Jan 2024 10:00:00 +0000")
            msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
            messages.append(msg)
        extract(source, tmp_path, messages)
        rows = client.get("/api/sources/mail/details-search", params={"order": "asc"}).json()["results"]
        shas = {r["attachments"][0]["filename"]: r["attachments"][0]["sha256"] for r in rows}
        yield client, source, shas


def test_image_and_pdf_thumbnails_are_small_webp_and_cached(mail):
    client, source, shas = mail
    for name in ("photo.png", "scan.pdf"):
        response = client.get(f"/api/sources/mail/attachments/{shas[name]}/thumbnail")
        assert response.status_code == 200, name
        assert response.headers["content-type"] == "image/webp"
        assert "immutable" in response.headers["cache-control"]
        img = Image.open(io.BytesIO(response.content))
        assert max(img.size) <= thumbnails.SIZE
    assert img.size[1] > img.size[0]  # the PDF page is portrait
    assert len(list((source.root / "thumbnails").rglob("*.webp"))) == 2


def test_unsupported_files_get_404_and_are_not_retried(mail, monkeypatch):
    client, source, shas = mail
    for name in ("logo.svg", "letter.docx"):
        assert client.get(f"/api/sources/mail/attachments/{shas[name]}/thumbnail").status_code == 404
    calls = []
    monkeypatch.setattr(thumbnails, "_render", lambda path: calls.append(path))
    assert client.get(f"/api/sources/mail/attachments/{shas['letter.docx']}/thumbnail").status_code == 404
    assert calls == []  # the cached "no preview" marker answered
    assert client.get("/api/sources/mail/attachments/" + "0" * 64 + "/thumbnail").status_code == 404


def test_decompression_bombs_are_refused(mail, tmp_path):
    _, source, _ = mail
    huge = tmp_path / "huge.png"
    Image.new("1", (20000, 20000)).save(huge)  # 400 megapixels, tiny file
    assert thumbnails._render(huge) is None


def test_inline_viewing_is_limited_to_safe_types(mail):
    client, _, shas = mail
    photo = client.get(f"/api/sources/mail/attachments/{shas['photo.png']}", params={"name": "photo.png", "inline": 1})
    assert photo.headers["content-disposition"].startswith("inline")
    assert photo.headers["x-content-type-options"] == "nosniff"
    svg = client.get(f"/api/sources/mail/attachments/{shas['logo.svg']}", params={"name": "logo.svg", "inline": 1})
    assert svg.headers["content-disposition"].startswith("attachment")
    plain = client.get(f"/api/sources/mail/attachments/{shas['photo.png']}", params={"name": "photo.png"})
    assert plain.headers["content-disposition"].startswith("attachment")
    # A photo named "attachment-1.bin" but sent as image/jpg opens inline as JPEG.
    named_bin = client.get(f"/api/sources/mail/attachments/{shas['photo.png']}",
                           params={"name": "attachment-1.bin", "inline": 1, "type": "image/jpg"})
    assert named_bin.headers["content-type"] == "image/jpeg"
    assert named_bin.headers["content-disposition"].startswith("inline")
    # A declared type outside the safe list is ignored.
    html = client.get(f"/api/sources/mail/attachments/{shas['logo.svg']}",
                      params={"name": "page.bin", "inline": 1, "type": "text/html"})
    assert html.headers["content-type"] == "application/octet-stream"
    assert html.headers["content-disposition"].startswith("attachment")


def test_amp_body_parts_are_not_saved_as_attachments():
    from email.message import EmailMessage

    from app.parser import parse_message
    msg = EmailMessage()
    msg["Subject"] = "Newsletter"
    msg.set_content("plain text")
    msg.add_alternative("<p>html</p>", subtype="html")
    msg.add_alternative(b"<html amp4email></html>", maintype="text", subtype="x-amp-html")
    parsed = parse_message(msg.as_bytes())
    assert parsed.attachments == []
    assert parsed.body_html == "<p>html</p>\n"
