"""Integration tests for FastAPI routes (/, /health, /map, /ingest, /extract, /chat)."""

import json

import pytest
from httpx import ASGITransport, AsyncClient

from backend import auth, main
from backend.models import LegalChunk


def _parse_sse(body: str) -> list[dict]:
    events = []
    for line in body.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


@pytest.fixture
async def async_client():
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as ac:
        yield ac


@pytest.fixture
def auth_headers():
    token = auth._create_token("tester@nyaya.ai")
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_root_and_request_id_header(async_client):
    res = await async_client.get("/", headers={"X-Request-ID": "req-123"})
    assert res.status_code == 200
    assert res.json() == {"name": "NyayaAI", "status": "ok", "docs": "/docs"}
    assert res.headers["X-Request-ID"] == "req-123"


@pytest.mark.asyncio
async def test_health_reports_ok_and_degraded(async_client, monkeypatch):
    import qdrant_client

    class _FakeInfo:
        points_count = 42

    class _FakeQdrant:
        def __init__(self, **kwargs):
            pass

        def get_collection(self, name):
            return _FakeInfo()

    monkeypatch.setattr(qdrant_client, "QdrantClient", _FakeQdrant)
    # Ensure SQLite schema exists for the DB health check
    auth._ensure_db_ready()

    res_ok = await async_client.get("/health")
    assert res_ok.status_code == 200
    body_ok = res_ok.json()
    assert body_ok["status"] == "ok"
    assert body_ok["checks"]["qdrant"] == "ok"
    assert body_ok["checks"]["qdrant_points"] == 42
    assert body_ok["checks"]["database"] == "ok"

    class _BrokenQdrant:
        def __init__(self, **kwargs):
            pass

        def get_collection(self, name):
            raise ConnectionError("qdrant offline")

    monkeypatch.setattr(qdrant_client, "QdrantClient", _BrokenQdrant)
    res_deg = await async_client.get("/health")
    assert res_deg.status_code == 200
    body_deg = res_deg.json()
    assert body_deg["status"] == "degraded"
    assert body_deg["checks"]["qdrant"] == "error: ConnectionError"


@pytest.mark.asyncio
async def test_map_endpoint_returns_expected_mappings(async_client):
    res_302 = await async_client.get("/map", params={"ipc": "302"})
    assert res_302.status_code == 200
    assert res_302.json()["bns"] == "103(1)"

    res_norm = await async_client.get("/map", params={"ipc": "Section 420."})
    assert res_norm.status_code == 200
    assert res_norm.json()["ipc"] == "420"
    assert res_norm.json()["bns"] == "341"

    res_missing = await async_client.get("/map", params={"ipc": "9999"})
    assert res_missing.status_code == 200
    assert res_missing.json()["bns"] == "Not Found"


@pytest.mark.asyncio
async def test_ingest_requires_admin_key_and_runs_when_authorized(async_client, monkeypatch):
    monkeypatch.setattr(main, "ADMIN_API_KEY", "")
    res_disabled = await async_client.post("/ingest")
    assert res_disabled.status_code == 403

    monkeypatch.setattr(main, "ADMIN_API_KEY", "super-secret-admin-key")
    res_bad_key = await async_client.post("/ingest", headers={"X-Admin-Key": "wrong"})
    assert res_bad_key.status_code == 403

    fake_chunks = [
        LegalChunk(text="Sec 302", section_number="302", law_type="IPC", page_number=1, source_file="ipc.pdf"),
        LegalChunk(text="Sec 304", section_number="304", law_type="IPC", page_number=2, source_file="ipc.pdf"),
    ]
    monkeypatch.setattr(main, "ingest_pdfs", lambda: fake_chunks)

    async def fake_index(chunks):
        return None

    monkeypatch.setattr(main, "index_chunks_to_qdrant", fake_index)

    res_ok = await async_client.post("/ingest", headers={"X-Admin-Key": "super-secret-admin-key"})
    assert res_ok.status_code == 200
    assert res_ok.json() == {"status": "success", "chunks_count": 2, "files_processed": 1}


@pytest.mark.asyncio
async def test_extract_endpoint_validation_and_success(async_client, auth_headers):
    res_unauth = await async_client.post("/extract", files={"file": ("note.txt", b"hello", "text/plain")})
    assert res_unauth.status_code == 403

    res_empty = await async_client.post(
        "/extract",
        headers=auth_headers,
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert res_empty.status_code == 400

    res_large = await async_client.post(
        "/extract",
        headers=auth_headers,
        files={"file": ("big.txt", b"x" * (main.MAX_UPLOAD_BYTES + 1), "text/plain")},
    )
    assert res_large.status_code == 413

    res_bad_ext = await async_client.post(
        "/extract",
        headers=auth_headers,
        files={"file": ("photo.png", b"fake-png", "image/png")},
    )
    assert res_bad_ext.status_code == 422

    res_ok = await async_client.post(
        "/extract",
        headers=auth_headers,
        files={"file": ("notice.txt", b"Legal notice under Section 138 NI Act.", "text/plain")},
    )
    assert res_ok.status_code == 200
    assert res_ok.json() == {
        "filename": "notice.txt",
        "text": "Legal notice under Section 138 NI Act.",
        "chars": 38,
        "truncated": False,
    }


@pytest.mark.asyncio
async def test_chat_rejects_blank_query(async_client, auth_headers):
    res = await async_client.post("/chat", headers=auth_headers, json={"query": "   "})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_chat_streams_kb_answer_and_citations(async_client, auth_headers, monkeypatch):
    sample_chunk = {
        "text": "Section 302 IPC prescribes punishment for murder.",
        "section_number": "302",
        "law_type": "IPC",
        "page_number": 12,
        "score": 0.92,
    }

    async def fake_retrieve(query, law_filter="ALL"):
        return [sample_chunk], "HIGH"

    async def fake_stream(query, chunks, law_filter, confidence, history):
        yield "Section 302 IPC "
        yield "covers murder."

    monkeypatch.setattr(main, "retrieve", fake_retrieve)
    monkeypatch.setattr(main, "stream_response", fake_stream)
    monkeypatch.setattr(main, "ENABLE_WEB_SEARCH", False)

    res = await async_client.post("/chat", headers=auth_headers, json={"query": "What is IPC 302?"})
    assert res.status_code == 200
    events = _parse_sse(res.text)

    tokens = "".join(e["content"] for e in events if e["type"] == "token")
    assert tokens == "Section 302 IPC covers murder."
    cit_event = next(e for e in events if e["type"] == "citations")
    assert cit_event["source"] == "kb"
    assert cit_event["confidence"] == "HIGH"
    assert cit_event["citations"][0]["section"] == "302"
    assert events[-1] == {"type": "done"}


@pytest.mark.asyncio
async def test_chat_routes_kb_refusal_to_web_search(async_client, auth_headers, monkeypatch):
    async def fake_retrieve(query, law_filter="ALL"):
        return [{"text": "unrelated", "section_number": "1", "law_type": "IPC", "page_number": 1}], "MEDIUM"

    async def fake_kb_stream(query, chunks, law_filter, confidence, history):
        yield "The knowledge base does not contain information on this."

    async def fake_rewrite(query, history):
        return "triple talaq act india"

    async def fake_web_search(query):
        return [{"title": "Triple Talaq Act", "url": "https://indiacode.nic.in/tt", "snippet": "Enacted in 2019."}]

    async def fake_web_stream(query, results, history):
        yield "Triple Talaq was criminalised in 2019."

    monkeypatch.setattr(main, "retrieve", fake_retrieve)
    monkeypatch.setattr(main, "stream_response", fake_kb_stream)
    monkeypatch.setattr(main, "rewrite_search_query", fake_rewrite)
    monkeypatch.setattr(main, "web_search", fake_web_search)
    monkeypatch.setattr(main, "stream_web_response", fake_web_stream)
    monkeypatch.setattr(main, "ENABLE_WEB_SEARCH", True)

    res = await async_client.post("/chat", headers=auth_headers, json={"query": "Explain triple talaq"})
    assert res.status_code == 200
    events = _parse_sse(res.text)

    tokens = "".join(e["content"] for e in events if e["type"] == "token")
    assert tokens == "Triple Talaq was criminalised in 2019."
    cit_event = next(e for e in events if e["type"] == "citations")
    assert cit_event["source"] == "web"
    assert cit_event["confidence"] == "WEB"
    assert cit_event["citations"][0]["url"] == "https://indiacode.nic.in/tt"


@pytest.mark.asyncio
async def test_chat_document_and_image_paths_skip_kb(async_client, auth_headers, monkeypatch):
    async def should_not_retrieve(*args, **kwargs):
        raise AssertionError("retrieve() should not be called when an attachment or image is present")

    async def fake_doc_stream(query, text, name, history):
        yield f"Summary of {name}: {text[:10]}"

    async def fake_vision_stream(query, data, mime, name, history):
        yield f"Image ({mime}) read."

    monkeypatch.setattr(main, "retrieve", should_not_retrieve)
    monkeypatch.setattr(main, "stream_document_response", fake_doc_stream)
    monkeypatch.setattr(main, "stream_vision_response", fake_vision_stream)

    doc_res = await async_client.post(
        "/chat",
        headers=auth_headers,
        json={"query": "Summarize", "attachment_text": "Agreement terms...", "attachment_name": "lease.txt"},
    )
    assert doc_res.status_code == 200
    doc_events = _parse_sse(doc_res.text)
    assert "".join(e["content"] for e in doc_events if e["type"] == "token") == "Summary of lease.txt: Agreement "
    assert next(e for e in doc_events if e["type"] == "citations")["source"] == "document"

    img_res = await async_client.post(
        "/chat",
        headers=auth_headers,
        json={"query": "What is this?", "image_data": "YWJj", "image_mime": "image/jpeg"},
    )
    assert img_res.status_code == 200
    img_events = _parse_sse(img_res.text)
    assert "".join(e["content"] for e in img_events if e["type"] == "token") == "Image (image/jpeg) read."
    assert next(e for e in img_events if e["type"] == "citations")["source"] == "image"
