"""Integration tests for the file-upload endpoint (Tier 2)."""
from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from app.models import Attachment
from app.routers import uploads as uploads_router


def _png_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (30, 150, 30)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _tmp_upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads_router.settings, "UPLOAD_DIR", str(tmp_path))


@pytest.mark.asyncio
async def test_image_upload_stores_row_and_file(auth_client, db_session, tmp_path):
    resp = await auth_client.post(
        "/api/uploads",
        files={"file": ("leaf.png", _png_bytes(), "image/png")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == "image"
    assert body["transcript"] is None

    row = (
        await db_session.execute(select(Attachment).where(Attachment.id == body["id"]))
    ).scalar_one()
    assert row.kind == "image"
    assert row.mime_type == "image/png"
    from pathlib import Path

    assert Path(row.path).read_bytes()  # file actually written


@pytest.mark.asyncio
async def test_audio_upload_is_transcribed(auth_client, monkeypatch):
    async def fake_transcribe(data, mime, **kwargs):
        return {"transcript": "আমার আলু গাছে দাগ", "provider": "gemini"}

    monkeypatch.setattr(uploads_router, "transcribe_audio", fake_transcribe)
    resp = await auth_client.post(
        "/api/uploads",
        files={"file": ("note.mp3", b"fake-audio-bytes", "audio/mpeg")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == "audio"
    assert body["transcript"] == "আমার আলু গাছে দাগ"
    assert body["warning"] is None


@pytest.mark.asyncio
async def test_audio_upload_survives_transcription_outage(auth_client, monkeypatch):
    async def boom(data, mime, **kwargs):
        raise uploads_router.TranscribeError("gemini down")

    monkeypatch.setattr(uploads_router, "transcribe_audio", boom)
    resp = await auth_client.post(
        "/api/uploads",
        files={"file": ("note.ogg", b"bytes", "audio/ogg")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["transcript"] is None
    assert "transcription unavailable" in body["warning"]


@pytest.mark.asyncio
async def test_unsupported_type_is_rejected(auth_client):
    resp = await auth_client.post(
        "/api/uploads",
        files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert resp.status_code == 415


@pytest.mark.asyncio
async def test_oversized_upload_is_rejected(auth_client, monkeypatch):
    monkeypatch.setattr(uploads_router.settings, "MAX_UPLOAD_MB", 0)
    resp = await auth_client.post(
        "/api/uploads",
        files={"file": ("leaf.png", _png_bytes(), "image/png")},
    )
    assert resp.status_code == 413


@pytest.mark.asyncio
async def test_uploaded_image_can_be_fetched_back(auth_client):
    img = _png_bytes()
    up = await auth_client.post(
        "/api/uploads", files={"file": ("leaf.png", img, "image/png")}
    )
    aid = up.json()["id"]
    got = await auth_client.get(f"/api/uploads/{aid}/content")
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("image/png")
    assert got.content == img


@pytest.mark.asyncio
async def test_direct_blob_upload_is_finalized_without_changing_attachment_contract(
    auth_client, db_session, monkeypatch
):
    from app.models import User

    user = (await db_session.execute(select(User))).scalar_one()
    blob_url = (
        "https://store123.private.blob.vercel-storage.com/"
        f"uploads/{user.id}/leaf.png"
    )
    image = _png_bytes()

    monkeypatch.setattr(uploads_router, "is_configured_blob_url", lambda url: True)

    async def fake_load(url):
        assert url == blob_url
        return image

    monkeypatch.setattr(uploads_router, "load_bytes", fake_load)
    resp = await auth_client.post(
        "/api/uploads/from-blob",
        json={"url": blob_url, "mime_type": "image/png"},
    )
    assert resp.status_code == 201
    body = resp.json()
    row = (
        await db_session.execute(select(Attachment).where(Attachment.id == body["id"]))
    ).scalar_one()
    assert row.path == blob_url
    assert row.kind == "image"

    access = await auth_client.get(f"/api/uploads/{body['id']}/blob-access")
    assert access.status_code == 200
    assert access.json() == {"url": blob_url, "mime_type": "image/png"}


@pytest.mark.asyncio
async def test_direct_blob_upload_cannot_finalize_another_users_path(
    auth_client, monkeypatch
):
    monkeypatch.setattr(uploads_router, "is_configured_blob_url", lambda url: True)
    resp = await auth_client.post(
        "/api/uploads/from-blob",
        json={
            "url": (
                "https://store123.private.blob.vercel-storage.com/"
                "uploads/999999/leaf.png"
            ),
            "mime_type": "image/png",
        },
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_content_missing_attachment_is_404(auth_client):
    resp = await auth_client.get("/api/uploads/999999/content")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_local_attachment_has_no_blob_access_url(auth_client):
    up = await auth_client.post(
        "/api/uploads",
        files={"file": ("leaf.png", _png_bytes(), "image/png")},
    )
    resp = await auth_client.get(f"/api/uploads/{up.json()['id']}/blob-access")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_history_endpoint_preserves_message_attachments(auth_client, db_session):
    # The list-messages response_model must NOT strip the attachments field
    # (regression: photo showed live but vanished on history refetch).
    from sqlalchemy import select

    from app.models import ChatMessage, ChatSession, User

    user = (await db_session.execute(select(User))).scalar_one()
    session = ChatSession(user_id=user.id, title="t")
    db_session.add(session)
    await db_session.commit()
    await db_session.refresh(session)
    db_session.add(
        ChatMessage(
            session_id=session.id,
            role="user",
            content="check this leaf",
            tool_trace=[],
            attachments=[{"id": 7, "kind": "image", "mime_type": "image/png"}],
        )
    )
    await db_session.commit()

    resp = await auth_client.get(f"/api/chat/sessions/{session.id}/messages")
    assert resp.status_code == 200
    msg = resp.json()["results"][0]
    assert msg["attachments"] == [{"id": 7, "kind": "image", "mime_type": "image/png"}]


@pytest.mark.asyncio
async def test_upload_requires_auth(client):
    resp = await client.post(
        "/api/uploads",
        files={"file": ("leaf.png", _png_bytes(), "image/png")},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,mime,expected", [("n.webm", "audio/webm", 201), ("l.png", "image/png", 503)]
)
async def test_read_only_filesystem_keeps_voice_notes_working(
    auth_client, monkeypatch, tmp_path, name, mime, expected
):
    """Vercel without a Blob store: transcribe audio, refuse images cleanly."""
    blocker = tmp_path / "not-a-directory"
    blocker.write_bytes(b"")
    monkeypatch.setattr(uploads_router.settings, "UPLOAD_DIR", str(blocker))
    monkeypatch.setattr(uploads_router.settings, "BLOB_READ_WRITE_TOKEN", "")

    async def fake_transcribe(data, mime, **kwargs):
        return {"transcript": "hello"}

    monkeypatch.setattr(uploads_router, "transcribe_audio", fake_transcribe)
    resp = await auth_client.post("/api/uploads", files={"file": (name, b"x", mime)})
    assert resp.status_code == expected
    if expected == 201:
        body = resp.json()
        assert body["transcript"] == "hello"
        content = await auth_client.get(f"/api/uploads/{body['id']}/content")
        assert content.status_code == 404
