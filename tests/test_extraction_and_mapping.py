"""Unit tests for document text extraction, IPC-BNS mapping, and legal facts."""

import pytest

from backend.extraction import MAX_EXTRACT_CHARS, extract_text
from backend.ipc_bns_map import IPC_BNS_MAP, detect_law_type, get_bns_mapping
from backend.legal_facts import (
    build_builtin_chunks,
    extract_section_from_query,
    get_section_profile,
    normalize_section,
)


def test_extract_text_supports_text_formats_and_truncation():
    res_txt = extract_text("notice.txt", b"  Hello legal world  ")
    assert res_txt == {"text": "Hello legal world", "truncated": False}

    res_md = extract_text("notes.MD", "# Heading\nBody".encode("utf-16"))
    assert "Heading" in res_md["text"]
    assert res_md["truncated"] is False

    oversized = ("A" * (MAX_EXTRACT_CHARS + 500)).encode("utf-8")
    res_trunc = extract_text("long.csv", oversized)
    assert len(res_trunc["text"]) == MAX_EXTRACT_CHARS
    assert res_trunc["truncated"] is True


@pytest.mark.parametrize(
    "filename,payload,expected_fragment",
    [
        ("empty.txt", b"   \n\t ", "No readable text found"),
        ("scan.png", b"\x89PNG", "Images aren't supported"),
        ("old.doc", b"legacy", "Legacy .doc"),
        ("archive.zip", b"PK", "Unsupported file type"),
    ],
)
def test_extract_text_rejects_unsupported_or_empty_files(filename, payload, expected_fragment):
    with pytest.raises(ValueError, match=expected_fragment):
        extract_text(filename, payload)


def test_ipc_bns_mapping_normalization_and_law_detection():
    mapped = get_bns_mapping("Section 420.")
    assert mapped is not None
    assert mapped["ipc"] == "420"
    assert mapped["bns"] == "341"

    assert get_bns_mapping("sec 498a")["bns"] == "85"
    assert get_bns_mapping("309")["bns"] == "N/A"
    assert get_bns_mapping("99999") is None

    assert detect_law_type("Bharatiya Nyaya Sanhita Section 103") == "BNS"
    assert detect_law_type("Criminal Procedure Code Section 154") == "CrPC"
    assert detect_law_type("General penal provisions") == "IPC"


def test_legal_facts_profile_and_builtin_chunks():
    assert normalize_section("sec 498a.") == "498A"
    assert extract_section_from_query("What is punishment under section 302?") == "302"
    assert extract_section_from_query("no numbers here") is None

    murder = get_section_profile("302")
    assert murder is not None
    assert murder["bailable"] is False
    assert murder["cognizable"] is True
    assert murder["bns"] == "103(1)"

    unreviewed = get_section_profile("341")
    assert unreviewed is not None
    assert unreviewed["bailable"] is None
    assert unreviewed["cognizable"] is None
    assert get_section_profile("99999") is None

    chunks = build_builtin_chunks()
    assert len(chunks) == len(IPC_BNS_MAP)
    assert all(c.law_type == "IPC" and c.source_file == "builtin_legal_reference" for c in chunks)
