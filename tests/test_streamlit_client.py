"""Streamlit HTTP client tests; no domain policy belongs in this layer."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from dockit.ui.streamlit_app import (
    DockItApiClient,
    DockItApiError,
    _access_token_from_user,
    _access_token_is_expired,
    _chat_history,
)


def _token_with_expiry(expiry: int) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"exp": expiry}).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def test_streamlit_access_token_comes_only_from_an_authenticated_user() -> None:
    class _User:
        is_logged_in = True
        tokens = {"access": "access-token"}

    class _AnonymousUser:
        is_logged_in = False
        tokens = {"access": "access-token"}

    assert _access_token_from_user(_User()) == "access-token"
    assert _access_token_from_user(_AnonymousUser()) is None


def test_expired_or_malformed_streamlit_access_token_is_rejected() -> None:
    assert _access_token_is_expired(_token_with_expiry(99), now=100) is True
    assert _access_token_is_expired(_token_with_expiry(101), now=100) is False
    assert _access_token_is_expired("not-a-jwt", now=100) is True


def test_chat_history_is_scoped_to_browser_identity_and_thread() -> None:
    session_state: dict[str, object] = {}

    history = _chat_history(
        session_state,
        access_token="first-access-token",
        thread_id="thread-1",
    )
    history.extend((("user", "Hello"), ("assistant", "Hi")))

    assert _chat_history(
        session_state,
        access_token="first-access-token",
        thread_id="thread-1",
    ) == [("user", "Hello"), ("assistant", "Hi")]
    assert _chat_history(
        session_state,
        access_token="second-access-token",
        thread_id="thread-1",
    ) == []
    assert _chat_history(
        session_state,
        access_token="first-access-token",
        thread_id="thread-2",
    ) == []


def test_ui_client_uses_versioned_api_and_auth_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "ok"})

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    client = DockItApiClient("https://api.example", "access-token", http_client=http_client)
    try:
        assert client.get_options("SHP1006") == {"status": "ok"}
        assert seen[0].url.path == "/api/v1/shipments/SHP1006/options"
        assert seen[0].headers["authorization"] == "Bearer access-token"
    finally:
        client.close()


def test_ui_client_reads_the_server_selected_current_shipment() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"shipment": {"shipment_id": "SHP1006"}})

    client = DockItApiClient(
        "https://api.example",
        "access-token",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    try:
        assert client.get_current_shipment() == {"shipment": {"shipment_id": "SHP1006"}}
        assert seen[0].url.path == "/api/v1/shipments/current"
    finally:
        client.close()


def test_ui_client_surfaces_standard_api_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(409, json={"code": "conflict", "message": "slot unavailable"})

    client = DockItApiClient(
        "https://api.example",
        "access-token",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    try:
        with pytest.raises(DockItApiError, match="slot unavailable"):
            client.create_hold("SHP1006", "SLOT-JAI-062", "2026-08-04T04:00:00Z")
    finally:
        client.close()


def test_ui_client_reports_delay_over_versioned_api() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "recorded"})

    client = DockItApiClient(
        "https://api.example",
        "access-token",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    try:
        assert client.report_delay(
            "SHP1006",
            {"reported_delay_minutes": 30, "reason_code": "TRAFFIC"},
        ) == {"status": "recorded"}
        assert seen[0].method == "POST"
        assert seen[0].url.path == "/api/v1/shipments/SHP1006/delays"
        assert seen[0].content == b'{"reported_delay_minutes":30,"reason_code":"TRAFFIC"}'
    finally:
        client.close()
