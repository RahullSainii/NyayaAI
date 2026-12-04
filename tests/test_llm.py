"""Unit tests for LLM prompt builders, citations, refusal detection, and rate limiting."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend import config
from backend.llm import citations as llm_citations
from backend.llm import client as llm_client
from backend.llm import streams as llm_streams
from backend.llm.citations import build_citations, build_web_citations, looks_like_refusal, rewrite_search_query
from backend.llm.prompts import build_kb_context, build_web_context, history_messages
from backend.llm.streams import (
    _format_local_answer,
    stream_document_response,
    stream_response,
    stream_vision_response,
    stream_web_response,
)
from backend.rate_limit import SlidingWindowLimiter, client_ip


def test_build_citations_and_web_citations():
    kb_cits = build_citations(
        [{"section_number": "302", "law_type": "IPC", "text": "x" * 250, "page_number": 5}]
    )
    assert kb_cits == [
        {"section": "302", "law_type": "IPC", "text_snippet": "x" * 200, "page_number": 5}
    ]

    web_cits = build_web_citations(
        [{"title": "Indian Kanoon", "url": "https://indiankanoon.org/doc/1", "snippet": "Judgment text"}]
    )
    assert web_cits[0]["law_type"] == "WEB"
    assert web_cits[0]["url"] == "https://indiankanoon.org/doc/1"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("The knowledge base doesn't have detailed information on this.", True),
        ("This topic is not covered in our knowledge base.", True),
        ("Section 302 IPC prescribes imprisonment for life or death.", False),
        ("", False),
    ],
)
def test_looks_like_refusal(text, expected):
    assert looks_like_refusal(text) is expected


def test_prompt_builders_and_history_normalization():
    assert "No relevant legal sections" in build_kb_context([])
    kb_ctx = build_kb_context([{"section_number": "420", "law_type": "IPC", "text": "Cheating", "page_number": 3}])
    assert kb_ctx == "[1] Section 420 (IPC), Page 3:\nCheating"

    web_ctx = build_web_context([{"title": "Act", "url": "https://example.com", "snippet": "Details"}])
    assert web_ctx == "[1] Act\nURL: https://example.com\nDetails"

    hist = [
        {"role": "user", "content": "q1"},
        {"role": "ai", "content": "a1"},
        {"role": "user", "content": ""},
        SimpleNamespace(role="assistant", content="a2"),
    ]
    normalized = history_messages(hist, limit=4)
    assert normalized == [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "assistant", "content": "a2"},
    ]


def test_model_chain_parsing_and_deduplication(monkeypatch):
    assert llm_client._parse_model_entry("llama-3.1-8b") == ("groq", "llama-3.1-8b")
    assert llm_client._parse_model_entry(" gemini : gemini-2.5-flash ") == ("gemini", "gemini-2.5-flash")

    monkeypatch.setattr(llm_client, "GROQ_MODEL", "llama-3.3-70b")
    monkeypatch.setattr(
        llm_client,
        "LLM_FALLBACKS",
        ["groq:llama-3.3-70b", "gemini:gemini-2.5-flash", "gemini:gemini-2.5-flash"],
    )
    assert list(llm_client._model_chain()) == [
        ("groq", "llama-3.3-70b"),
        ("gemini", "gemini-2.5-flash"),
    ]


def test_format_local_answer_uses_section_facts_when_known():
    ans = _format_local_answer(
        "Tell me about Section 302",
        [{"section_number": "302", "law_type": "IPC", "page_number": 1}],
        "HIGH",
    )
    assert "Punishment for murder" in ans
    assert "Section 103(1)" in ans
    assert "Confidence level: HIGH" in ans


def test_rate_limiter_enforces_limit_and_client_ip():
    limiter = SlidingWindowLimiter(max_requests=2, window_seconds=60)
    limiter.check("1.2.3.4")
    limiter.check("1.2.3.4")
    with pytest.raises(HTTPException) as exc_info:
        limiter.check("1.2.3.4")
    assert exc_info.value.status_code == 429
    assert "Retry-After" in exc_info.value.headers

    req_xff = SimpleNamespace(headers={"x-forwarded-for": "10.0.0.1, 10.0.0.2"}, client=None)
    assert client_ip(req_xff) == "10.0.0.1"

    req_real = SimpleNamespace(headers={"x-real-ip": "192.168.1.5"}, client=None)
    assert client_ip(req_real) == "192.168.1.5"

    req_direct = SimpleNamespace(headers={}, client=SimpleNamespace(host="127.0.0.1"))
    assert client_ip(req_direct) == "127.0.0.1"


@pytest.mark.asyncio
async def test_rewrite_search_query_handles_llm_success_and_fallback(monkeypatch):
    async def fake_complete_ok(messages, max_tokens=40):
        return '"Section 498A IPC cruelty India"'

    monkeypatch.setattr(llm_citations, "complete", fake_complete_ok)
    rewritten = await rewrite_search_query("What happens for dowry harassment?", [{"role": "user", "content": "IPC 498A"}])
    assert rewritten == "Section 498A IPC cruelty India"

    async def fake_complete_fail(messages, max_tokens=40):
        raise RuntimeError("LLM down")

    monkeypatch.setattr(llm_citations, "complete", fake_complete_fail)
    assert await rewrite_search_query("Original query") == "Original query"


@pytest.mark.asyncio
async def test_stream_fallbacks_work_without_external_llm_keys(monkeypatch):
    monkeypatch.setattr(llm_client, "GROQ_API_KEY", "")
    monkeypatch.setattr(llm_client, "GEMINI_API_KEY", "")
    monkeypatch.setattr(llm_client, "_client", None)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")

    # KB stream falls back to local structured answer when no LLM keys exist
    kb_tokens = []
    async for tok in stream_response(
        "Is Section 302 bailable?",
        [{"section_number": "302", "law_type": "IPC", "page_number": 1, "text": "Murder"}],
        confidence="HIGH",
    ):
        kb_tokens.append(tok)
    kb_text = "".join(kb_tokens)
    assert "non-bailable" in kb_text
    assert "103(1)" in kb_text

    # Web stream falls back to raw snippets
    web_tokens = []
    async for tok in stream_web_response(
        "query",
        [{"title": "SC Ruling", "url": "https://indiankanoon.org/1", "snippet": "Held valid"}],
    ):
        web_tokens.append(tok)
    assert "SC Ruling" in "".join(web_tokens)

    # Document stream handles blank docs cleanly
    doc_tokens = []
    async for tok in stream_document_response("Summarize", "   "):
        doc_tokens.append(tok)
    assert "couldn't read" in "".join(doc_tokens)

    # Vision stream explains missing key cleanly, and uses mocked Gemini when configured
    vis_missing = []
    async for tok in stream_vision_response("Read notice", "YWJj"):
        vis_missing.append(tok)
    assert "vision-capable" in "".join(vis_missing)

    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(llm_streams, "_model_chain", lambda: [("gemini", "gemini-2.5-flash")])

    async def fake_vision(model, system_text, question, image_b64, mime):
        return "Notice demands payment in 15 days."

    monkeypatch.setattr(llm_streams, "gemini_generate_vision", fake_vision)
    vis_ok = []
    async for tok in stream_vision_response("Read notice", "YWJj", image_mime="image/png"):
        vis_ok.append(tok)
    assert "".join(vis_ok) == "Notice demands payment in 15 days."
