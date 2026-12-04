"""Integration tests for authentication routes and password/token validation."""

import time
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from backend import auth, config
from backend.main import app


@pytest.fixture
async def async_client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


@pytest.mark.asyncio
async def test_register_and_login(async_client):
    reg_data = {
        "email": "testuser@nyaya.ai",
        "password": "Password123!",
        "name": "Test User",
    }
    res_reg = await async_client.post("/auth/register", json=reg_data)
    assert res_reg.status_code == 200

    # Duplicate email is rejected
    res_dup = await async_client.post("/auth/register", json=reg_data)
    assert res_dup.status_code == 409

    # Login
    res_login = await async_client.post(
        "/auth/login",
        json={"email": "testuser@nyaya.ai", "password": "Password123!"},
    )
    assert res_login.status_code == 200
    token_data = res_login.json()
    assert "token" in token_data
    assert token_data["user"]["email"] == "testuser@nyaya.ai"

    # Refresh
    res_refresh = await async_client.post("/auth/refresh", json={"token": token_data["token"]})
    assert res_refresh.status_code == 200
    assert "token" in res_refresh.json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "weak_password,detail_fragment",
    [
        ("Ab1", "8 characters"),
        ("alllowercase1", "uppercase"),
        ("ALLUPPERCASE1", "lowercase"),
        ("NoDigitsHere", "digit"),
    ],
)
async def test_register_rejects_weak_passwords(async_client, weak_password, detail_fragment):
    res = await async_client.post(
        "/auth/register",
        json={"email": "weak@nyaya.ai", "password": weak_password, "name": "Weak"},
    )
    assert res.status_code == 400
    assert detail_fragment in res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_login_invalid_credentials_returns_401(async_client):
    await async_client.post(
        "/auth/register",
        json={"email": "alice@nyaya.ai", "password": "Password123!", "name": "Alice"},
    )
    res_wrong = await async_client.post(
        "/auth/login",
        json={"email": "alice@nyaya.ai", "password": "WrongPassword1!"},
    )
    assert res_wrong.status_code == 401

    res_missing = await async_client.post(
        "/auth/login",
        json={"email": "nobody@nyaya.ai", "password": "Password123!"},
    )
    assert res_missing.status_code == 401


@pytest.mark.asyncio
async def test_refresh_rejects_invalid_and_stale_tokens(async_client):
    res_bad = await async_client.post("/auth/refresh", json={"token": "not-a-jwt"})
    assert res_bad.status_code == 401

    stale_exp = int(time.time()) - (8 * 24 * 3600)
    stale_token = jwt.encode(
        {"sub": "alice@nyaya.ai", "exp": stale_exp},
        config.JWT_SECRET,
        algorithm=config.JWT_ALGORITHM,
    )
    res_stale = await async_client.post("/auth/refresh", json={"token": stale_token})
    assert res_stale.status_code == 401


@pytest.mark.asyncio
async def test_reset_password_updates_credentials(async_client):
    await async_client.post(
        "/auth/register",
        json={"email": "reset@nyaya.ai", "password": "OldPassword1!", "name": "Reset User"},
    )
    reset_token = jwt.encode(
        {"sub": "reset@nyaya.ai", "exp": datetime.now(UTC) + timedelta(hours=1)},
        config.JWT_SECRET,
        algorithm=config.JWT_ALGORITHM,
    )
    res_reset = await async_client.post(
        "/auth/reset-password",
        json={"token": reset_token, "password": "NewPassword2!"},
    )
    assert res_reset.status_code == 200

    res_old = await async_client.post(
        "/auth/login",
        json={"email": "reset@nyaya.ai", "password": "OldPassword1!"},
    )
    assert res_old.status_code == 401

    res_new = await async_client.post(
        "/auth/login",
        json={"email": "reset@nyaya.ai", "password": "NewPassword2!"},
    )
    assert res_new.status_code == 200


@pytest.mark.asyncio
async def test_google_login_provisions_verified_user_and_rejects_unverified(async_client, monkeypatch):
    class _FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeClient:
        def __init__(self, response):
            self._response = response

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None):
            if isinstance(self._response, Exception):
                raise self._response
            return self._response

    # Missing token
    res_empty = await async_client.post("/auth/google", json={"access_token": ""})
    assert res_empty.status_code == 400

    # Unverified Google account
    monkeypatch.setattr(
        auth.httpx,
        "AsyncClient",
        lambda **kwargs: _FakeClient(_FakeResponse(200, {"email": "u@gmail.com", "email_verified": False})),
    )
    res_unverified = await async_client.post("/auth/google", json={"access_token": "tok"})
    assert res_unverified.status_code == 401

    # Google network failure -> 502
    monkeypatch.setattr(
        auth.httpx,
        "AsyncClient",
        lambda **kwargs: _FakeClient(httpx.ConnectError("network down")),
    )
    res_err = await async_client.post("/auth/google", json={"access_token": "tok"})
    assert res_err.status_code == 502

    # Valid verified Google user
    monkeypatch.setattr(
        auth.httpx,
        "AsyncClient",
        lambda **kwargs: _FakeClient(
            _FakeResponse(200, {"email": "guser@gmail.com", "name": "Google User", "email_verified": True})
        ),
    )
    res_ok = await async_client.post("/auth/google", json={"access_token": "valid-google-token"})
    assert res_ok.status_code == 200
    body = res_ok.json()
    assert body["user"]["email"] == "guser@gmail.com"
    assert body["user"]["name"] == "Google User"
    assert "token" in body


@pytest.mark.asyncio
async def test_unauthorized_access(async_client):
    res = await async_client.post("/chat", json={"query": "Hello"})
    assert res.status_code == 403

    res = await async_client.post(
        "/chat",
        json={"query": "Hello"},
        headers={"Authorization": "Bearer invalid_token"},
    )
    assert res.status_code in (401, 403)
