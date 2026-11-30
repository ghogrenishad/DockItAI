"""Roadmap-selected Streamlit client; domain policy remains in the HTTP API."""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import uuid4

import httpx


class DockItApiError(RuntimeError):
    """Raised when the DockIt API returns a standard error response."""


def _access_token_from_user(user: object) -> str | None:
    """Read Streamlit's server-side exposed Cognito access token without rendering it."""

    if not getattr(user, "is_logged_in", False):
        return None
    tokens = getattr(user, "tokens", None)
    if tokens is None:
        return None
    try:
        token = tokens["access"]
    except (KeyError, TypeError):
        return None
    return token if isinstance(token, str) and token else None


def _access_token_is_expired(token: str, *, now: float | None = None) -> bool:
    """Use the untrusted expiry only to end a UI session; the API verifies the JWT."""

    try:
        encoded_payload = token.split(".")[1]
        padded_payload = encoded_payload + "=" * (-len(encoded_payload) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded_payload))
        expires_at = payload["exp"]
    except (IndexError, KeyError, TypeError, ValueError):
        return True
    if not isinstance(expires_at, int):
        return True
    return expires_at <= (time.time() if now is None else now)


def _chat_history(
    session_state: MutableMapping[str, object],
    *,
    access_token: str,
    thread_id: str,
) -> list[tuple[str, str]]:
    """Return UI-only chat history scoped to one browser identity and thread."""

    identity = sha256(f"{access_token}\0{thread_id}".encode()).hexdigest()
    key = f"dockit_chat_history:{identity}"
    stored = session_state.get(key)
    if not isinstance(stored, list):
        history: list[tuple[str, str]] = []
        session_state[key] = history
        return history

    history = []
    for entry in stored:
        if (
            not isinstance(entry, tuple)
            or len(entry) != 2
            or not isinstance(entry[0], str)
            or not isinstance(entry[1], str)
        ):
            session_state[key] = history
            return history
        history.append((entry[0], entry[1]))
    session_state[key] = history
    return history


@dataclass
class DockItApiClient:
    """Small HTTP client used by Streamlit without copied workflow logic."""

    base_url: str
    access_token: str
    timeout_seconds: float = 10.0
    http_client: httpx.Client | None = None

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")

    def close(self) -> None:
        if self.http_client is not None:
            self.http_client.close()

    def list_shipments(self, *, cursor: str | None = None, limit: int = 20) -> dict[str, object]:
        params: dict[str, str | int] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        return self._request("GET", "/shipments", params=params)

    def get_current_shipment(self) -> dict[str, object]:
        return self._request("GET", "/shipments/current")

    def get_options(self, shipment_id: str) -> dict[str, object]:
        return self._request("GET", f"/shipments/{shipment_id}/options")

    def report_delay(self, shipment_id: str, payload: dict[str, object]) -> dict[str, object]:
        return self._request("POST", f"/shipments/{shipment_id}/delays", json_body=payload)

    def create_hold(
        self,
        shipment_id: str,
        slot_id: str,
        options_observed_at_utc: str,
    ) -> dict[str, object]:
        return self._request(
            "POST",
            f"/shipments/{shipment_id}/holds",
            json_body={
                "slot_id": slot_id,
                "options_observed_at_utc": options_observed_at_utc,
            },
        )

    def confirm_hold(self, hold_id: str, idempotency_key: str) -> dict[str, object]:
        return self._request(
            "POST",
            f"/holds/{hold_id}/confirm",
            extra_headers={"Idempotency-Key": idempotency_key},
        )

    def cancel_hold(self, hold_id: str) -> dict[str, object]:
        return self._request("DELETE", f"/holds/{hold_id}")

    def send_message(self, thread_id: str, message: str) -> dict[str, object]:
        return self._request(
            "POST",
            f"/chat/{thread_id}/messages",
            json_body={"message": message},
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: Any = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, object]:
        headers = {"Authorization": f"Bearer {self.access_token}"} if self.access_token else {}
        if extra_headers is not None:
            headers.update(extra_headers)
        try:
            response = (
                self.http_client.request(
                    method,
                    self.base_url + "/api/v1" + path,
                    headers=headers,
                    params=params,
                    json=json_body,
                )
                if self.http_client is not None
                else httpx.request(
                    method,
                    self.base_url + "/api/v1" + path,
                    headers=headers,
                    timeout=self.timeout_seconds,
                    params=params,
                    json=json_body,
                )
            )
        except httpx.HTTPError as error:
            raise DockItApiError("DockIt API is unavailable") from error
        if response.is_error:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            message = payload.get("message") if isinstance(payload, dict) else None
            raise DockItApiError(str(message or "DockIt API request failed"))
        payload = response.json()
        if not isinstance(payload, dict):
            raise DockItApiError("DockIt API returned an invalid response")
        return {str(key): value for key, value in payload.items()}


def run() -> None:
    """Render the pilot UI as a client of the authenticated HTTP API."""

    import streamlit as st

    st.set_page_config(page_title="DockIt AI", page_icon="D")
    st.title("DockIt AI")
    st.caption("Driver exception management through the DockIt API")

    access_token = _access_token_from_user(st.user)
    if not access_token:
        st.write("Sign in with your approved SetuHaul pilot account to continue.")
        if st.button("Sign in with SetuHaul", type="primary"):
            st.login()
        return

    if _access_token_is_expired(access_token):
        st.warning("Your session has expired. Please sign in again.")
        if st.button("Sign in again", type="primary"):
            st.logout()
        return

    if st.sidebar.button("Sign out"):
        st.logout()
        return

    base_url = os.getenv("DOCKIT_API_BASE_URL", "http://127.0.0.1:8000")
    client = DockItApiClient(base_url, access_token)
    try:
        _render_driver_workspace(st, client)
    except DockItApiError as error:
        st.error(str(error))
    finally:
        client.close()


def _render_driver_workspace(st, client: DockItApiClient) -> None:  # type: ignore[no-untyped-def]
    current_payload = client.get_current_shipment()
    shipment = current_payload.get("shipment")
    if not isinstance(shipment, dict):
        st.info("Grab a coffee and relax — you don't have any ongoing trips.")
        return

    shipment_id = str(shipment["shipment_id"])
    current_eta = shipment.get("effective_eta_at_utc") or "unavailable"
    st.subheader("Current shipment")
    shipment_col, eta_col = st.columns(2)
    shipment_col.metric("Shipment", shipment_id)
    eta_col.metric("Current ETA", str(current_eta))

    st.subheader("Conversation")
    thread_id = st.session_state.setdefault("dockit_thread", str(uuid4()))
    history = _chat_history(
        st.session_state,
        access_token=client.access_token,
        thread_id=str(thread_id),
    )
    for role, text in history:
        st.chat_message(role).write(text)

    _render_action_cards(st, client, shipment_id, history)

    message = st.chat_input("Ask about your current shipment")
    if message:
        response = client.send_message(str(thread_id), message)
        assistant_message = str(response.get("message", "No response"))
        history.extend((("user", message), ("assistant", assistant_message)))
        st.chat_message("user").write(message)
        st.chat_message("assistant").write(assistant_message)


def _pilot_state_key(access_token: str, name: str) -> str:
    """Scope guided-action UI state to one authenticated browser session."""

    return f"dockit_pilot:{name}:{sha256(access_token.encode()).hexdigest()}"


def _append_exchange(st, history: list[tuple[str, str]], user: str, assistant: str) -> None:  # type: ignore[no-untyped-def]
    history.extend((("user", user), ("assistant", assistant)))
    st.chat_message("user").write(user)
    st.chat_message("assistant").write(assistant)


def _render_action_cards(  # type: ignore[no-untyped-def]
    st,
    client: DockItApiClient,
    shipment_id: str,
    history: list[tuple[str, str]],
) -> None:
    """Render typed pilot actions; the API, not free text, owns operational intent."""

    state_key = _pilot_state_key(client.access_token, "action")
    options_key = _pilot_state_key(client.access_token, "options")
    hold_key = _pilot_state_key(client.access_token, "hold")
    booking_key = _pilot_state_key(client.access_token, "booking")

    delay_col, slots_col = st.columns(2)
    with delay_col:
        with st.container(border=True):
            st.markdown("#### Report a delay")
            st.caption("Record a delay for your current shipment.")
            if st.button("Report a delay", key=f"delay:{shipment_id}"):
                st.session_state[state_key] = "delay"
    with slots_col:
        with st.container(border=True):
            st.markdown("#### Find feasible slots")
            st.caption("See valid replacement slots, then explicitly confirm a booking.")
            if st.button("Find feasible slots", key=f"slots:{shipment_id}"):
                st.session_state[state_key] = "slots"
                st.session_state[options_key] = client.get_options(shipment_id)

    if st.session_state.get(state_key) == "delay":
        with st.form(f"delay-form:{shipment_id}"):
            delay_minutes = st.number_input(
                "Additional delay in minutes",
                min_value=1,
                max_value=1_440,
                value=15,
                step=5,
            )
            reason_code = st.text_input("Reason code (optional)", max_chars=64)
            submitted = st.form_submit_button("Record delay")
        if submitted:
            payload: dict[str, object] = {"reported_delay_minutes": int(delay_minutes)}
            if reason_code.strip():
                payload["reason_code"] = reason_code.strip()
            response = client.report_delay(shipment_id, payload)
            st.session_state.pop(state_key, None)
            st.session_state.pop(options_key, None)
            st.session_state.pop(hold_key, None)
            _append_exchange(
                st,
                history,
                f"Report a {int(delay_minutes)} minute delay.",
                "Delay recorded. Updated ETA: "
                f"{response.get('declared_eta_at_utc', 'unavailable')}",
            )

    options_payload = st.session_state.get(options_key)
    hold = st.session_state.get(hold_key)
    if isinstance(options_payload, dict):
        options = options_payload.get("options")
        observed_at = options_payload.get("observed_at_utc")
        if not isinstance(options, list) or not options:
            st.info("No feasible slots are available right now.")
        elif not isinstance(observed_at, str):
            st.error("Slot options are missing their observation time. Please search again.")
        else:
            st.markdown("#### Feasible slots")
            for option in options:
                if not isinstance(option, dict):
                    continue
                slot_id = option.get("slot_id")
                starts_at = option.get("slot_start_at_utc")
                if not isinstance(slot_id, str) or not isinstance(starts_at, str):
                    continue
                with st.container(border=True):
                    st.write(f"{slot_id} — {starts_at}")
                    if option.get("requires_operations_approval") is True:
                        st.caption("This option requires operations approval.")
                    if st.button(
                        "Hold this slot for five minutes",
                        key=f"hold:{slot_id}",
                        disabled=isinstance(hold, dict)
                        or option.get("requires_operations_approval") is True,
                    ):
                        st.session_state[hold_key] = client.create_hold(
                            shipment_id,
                            slot_id,
                            observed_at,
                        )

    hold = st.session_state.get(hold_key)
    if isinstance(hold, dict):
        hold_id = hold.get("hold_id")
        slot_id = hold.get("slot_id")
        expires_at = hold.get("expires_at_utc")
        if isinstance(hold_id, str) and isinstance(slot_id, str):
            st.warning(f"{slot_id} is held until {expires_at}. Do you want to book it?")
            confirm_col, cancel_col = st.columns(2)
            if confirm_col.button("Confirm booking", key=f"confirm:{hold_id}"):
                key_name = _pilot_state_key(client.access_token, f"confirm:{hold_id}")
                idempotency_key = st.session_state.setdefault(key_name, f"ui-{uuid4().hex}")
                st.session_state[booking_key] = client.confirm_hold(hold_id, str(idempotency_key))
                st.session_state.pop(hold_key, None)
                st.session_state.pop(options_key, None)
            if cancel_col.button("Release hold", key=f"release:{hold_id}"):
                st.session_state[booking_key] = client.cancel_hold(hold_id)
                st.session_state.pop(hold_key, None)
                st.session_state.pop(options_key, None)

    booking = st.session_state.get(booking_key)
    if isinstance(booking, dict):
        status = booking.get("status")
        if status == "RELEASED":
            st.info("The slot hold was released.")
        else:
            st.success(f"Appointment confirmed for slot {booking.get('slot_id', 'unavailable')}.")


if __name__ == "__main__":
    run()
