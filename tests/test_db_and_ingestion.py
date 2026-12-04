"""Tests for SQLite persistence helpers and PDF/builtin corpus ingestion."""

import json
import tempfile
from pathlib import Path

from backend import db, ingestion
from backend.models import LegalChunk


def test_db_document_chunk_and_chat_persistence():
    db.initialize_database()
    user_id = db.create_or_replace_user("Ravi", "Ravi@Example.com", "hashed-pw")
    assert user_id > 0

    fetched = db.get_user_by_email("ravi@example.com")
    assert fetched is not None
    assert fetched["name"] == "Ravi"

    doc_id = db.ensure_document("ipc.pdf", "/data/ipc.pdf", "IPC", status="pending")
    assert doc_id > 0
    doc_id_again = db.ensure_document("ipc.pdf", "/data/ipc.pdf", "IPC", status="processed")
    assert doc_id_again == doc_id

    db.insert_chunks_bulk(
        doc_id,
        [("302", 12, "Punishment for murder"), ("304", 13, "Culpable homicide")],
    )
    rows = db.fetch_all("SELECT section_number, page_number FROM chunks WHERE document_id = ? ORDER BY id", (doc_id,))
    assert rows == [
        {"section_number": "302", "page_number": 12},
        {"section_number": "304", "page_number": 13},
    ]

    db.clear_chunks_for_document(doc_id)
    assert db.fetch_all("SELECT id FROM chunks WHERE document_id = ?", (doc_id,)) == []

    session_id = db.create_chat_session(user_id, "  Bail inquiry  ")
    msg_id = db.insert_chat_message(session_id, "user", "Is IPC 302 bailable?", citations_json="[]")
    assert session_id > 0
    assert msg_id > 0


def test_db_migrates_legacy_users_json():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        legacy_file = Path(tmp_dir) / "legacy_users.json"
        legacy_file.write_text(
            json.dumps({
                "valid@nyaya.ai": {"name": "Legacy", "password_hash": "$2b$12$hash"},
                "incomplete@nyaya.ai": {"name": ""},
                "bad_entry": "not-a-dict",
            }),
            encoding="utf-8",
        )
        db.initialize_database()
        migrated = db.migrate_users_from_legacy_json(str(legacy_file))
        assert migrated == 1
        assert db.get_user_by_email("valid@nyaya.ai")["name"] == "Legacy"


def test_ingest_pdfs_falls_back_to_builtin_chunks_and_builds_bm25(monkeypatch):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        monkeypatch.setattr(ingestion, "ENABLE_PDF_INGESTION", False)
        chunks = ingestion.ingest_pdfs()
        assert len(chunks) > 100
        assert ingestion.get_chunks() == chunks
        assert ingestion.get_bm25_index() is not None

        # Empty data directory with PDF ingestion enabled also falls back cleanly
        monkeypatch.setattr(ingestion, "ENABLE_PDF_INGESTION", True)
        empty_dir = Path(tmp_dir) / "empty_pdfs"
        chunks_empty = ingestion.ingest_pdfs(data_dir=str(empty_dir))
        assert empty_dir.exists()
        assert len(chunks_empty) > 100


def test_parse_cache_roundtrip_and_version_invalidation(monkeypatch):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        cache_path = Path(tmp_dir) / "chunk_cache.json"
        monkeypatch.setattr(ingestion, "ENABLE_PARSE_CACHE", True)
        monkeypatch.setattr(ingestion, "PARSE_CACHE_PATH", str(cache_path))

        sample = [LegalChunk(text="Sec 302", section_number="302", law_type="IPC", page_number=1, source_file="ipc.pdf")]
        raw = ingestion._chunks_to_cache(sample)
        restored = ingestion._chunks_from_cache(raw)
        assert restored == sample

        ingestion._save_parse_cache({"version": ingestion._CACHE_VERSION, "files": {"ipc.pdf": {"chunks": raw}}})
        loaded = ingestion._load_parse_cache()
        assert "ipc.pdf" in loaded["files"]

        # Version mismatch invalidates cache
        cache_path.write_text(json.dumps({"version": 999, "files": {"old.pdf": {}}}), encoding="utf-8")
        invalidated = ingestion._load_parse_cache()
        assert invalidated == {"version": ingestion._CACHE_VERSION, "files": {}}
