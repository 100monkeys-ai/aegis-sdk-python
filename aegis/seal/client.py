# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026 100monkeys.ai
"""Async SEAL protocol client."""

from __future__ import annotations

import base64
import binascii
import os
from typing import Any, Dict, Mapping, Optional

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .crypto import Ed25519Key
from .envelope import create_seal_envelope


class SEALError(Exception):
    """Base exception for SEAL protocol errors."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AttestationResult:
    """Structured result from a successful SEAL attestation handshake."""

    def __init__(
        self,
        security_token: str,
        expires_at: str,
        session_id: Optional[str] = None,
    ) -> None:
        self.security_token = security_token
        self.expires_at = expires_at
        self.session_id = session_id


class SEALClient:
    """Async Python client for the SEAL protocol.

    Manages ephemeral keypair lifecycle, attestation handshake, and signed
    tool calls against any SEAL-compliant gateway.
    """

    def __init__(self, gateway_url: str, workload_id: str, security_scope: str) -> None:
        self.gateway_url = gateway_url.rstrip("/")
        self.workload_id = workload_id
        self.security_scope = security_scope
        self._key: Optional[Ed25519Key] = None
        self._security_token: Optional[str] = None
        self._expires_at: Optional[str] = None
        self._session_id: Optional[str] = None
        # Set by from_env: calls go to the orchestrator's /v1/seal/invoke,
        # which answers the tool's result as the body, or a refusal.
        self._issued = False

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "SEALClient":
        """A client for the SEAL session a run's container is issued at start.

        The orchestrator starts every agent container with its session:
        ``AEGIS_SEAL_TOKEN`` (the security token), ``AEGIS_SEAL_PRIVATE_KEY``
        (the session's Ed25519 private key, base64) and
        ``AEGIS_ORCHESTRATOR_URL``. The client signs each call with that key
        and sends it to the orchestrator's ``/v1/seal/invoke``; it does not
        attest. ``environ`` defaults to ``os.environ``.
        """
        env = os.environ if environ is None else environ

        def required(name: str) -> str:
            value = env.get(name, "")
            if not value:
                raise SEALError(f"{name} is not set: this process was not issued a SEAL session")
            return value

        url = required("AEGIS_ORCHESTRATOR_URL")
        token = required("AEGIS_SEAL_TOKEN")
        encoded_key = required("AEGIS_SEAL_PRIVATE_KEY")
        try:
            seed = base64.b64decode(encoded_key, validate=True)
            private_key = Ed25519PrivateKey.from_private_bytes(seed)
        except (binascii.Error, ValueError) as e:
            raise SEALError("AEGIS_SEAL_PRIVATE_KEY is not a base64 Ed25519 private key") from e

        client = cls(url, workload_id="", security_scope="")
        client._key = Ed25519Key(private_key)
        client._security_token = token
        client._issued = True
        return client

    async def attest(self) -> AttestationResult:
        """Perform the attestation handshake with the SEAL Gateway."""
        self._key = Ed25519Key.generate()
        async with httpx.AsyncClient(timeout=10) as http:
            response = await http.post(
                f"{self.gateway_url}/v1/seal/attest",
                json={
                    "public_key": self._key.get_public_key_base64(),
                    "workload_id": self.workload_id,
                    "security_context": self.security_scope,
                },
            )
            response.raise_for_status()
            data: Dict[str, Any] = response.json()

        if data.get("status") == "error":
            raise SEALError(f"Attestation failed: {data.get('message', 'Unknown error')}")

        self._security_token = str(data["security_token"])
        self._expires_at = str(data["expires_at"])
        self._session_id = data.get("session_id")

        return AttestationResult(
            security_token=self._security_token,
            expires_at=self._expires_at,
            session_id=self._session_id,
        )

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Make a SEAL-wrapped JSON-RPC tool call through the Gateway."""
        if not self._security_token or not self._key:
            raise SEALError("No security token available. Must call attest() first.")

        mcp_payload: Dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": f"req-{os.urandom(8).hex()}",
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
            },
        }
        envelope = create_seal_envelope(
            security_token=self._security_token,
            mcp_payload=mcp_payload,
            private_key=self._key,
        )

        async with httpx.AsyncClient(timeout=30) as http:
            response = await http.post(
                f"{self.gateway_url}/v1/seal/invoke",
                json=envelope,
            )

        if self._issued:
            return self._orchestrator_answer(response)

        if not response.is_success:
            try:
                error_data: Dict[str, Any] = response.json()
                if error_data.get("status") == "error":
                    raise SEALError(f"SEAL Gateway Rejected: {error_data['error']['message']}")
            except (ValueError, KeyError):
                response.raise_for_status()

        seal_response: Dict[str, Any] = response.json()
        if seal_response.get("status") == "error":
            raise SEALError(f"SEAL Gateway Error: {seal_response['error']['message']}")

        payload: Dict[str, Any] = seal_response.get("payload", {})
        if "error" in payload:
            raise SEALError(f"MCP Tool Error: {payload['error']}")

        return payload.get("result", {})  # type: ignore[no-any-return]

    @staticmethod
    def _orchestrator_answer(response: httpx.Response) -> Dict[str, Any]:
        """The orchestrator's answer: the tool's result, or its refusal
        ``{"status", "error": {"code", "message"}}`` raised as a SEALError."""
        if not response.is_success:
            try:
                error: Dict[str, Any] = response.json().get("error", {})
                code, message = error["code"], error["message"]
            except (ValueError, KeyError, AttributeError):
                raise SEALError(
                    f"SEAL call failed with HTTP {response.status_code}",
                    status_code=response.status_code,
                ) from None
            raise SEALError(f"{code}: {message}", status_code=response.status_code)
        result: Dict[str, Any] = response.json()
        return result

    def erase(self) -> None:
        """Zero out the ephemeral private key bytes."""
        if self._key is not None:
            self._key.erase()
            self._key = None
