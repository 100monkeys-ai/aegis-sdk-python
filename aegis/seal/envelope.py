# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026 100monkeys.ai
"""SEAL envelope construction and canonical message serialisation."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict

import rfc8785

from .crypto import Ed25519Key


def parse_iso8601_to_unix(timestamp_iso: str) -> int:
    """Parse an ISO 8601 UTC timestamp string to a Unix epoch integer."""
    clean_iso = timestamp_iso.replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean_iso)
    return int(dt.timestamp())


# The largest magnitude an I-JSON number may have (RFC 7493 section 2.2).
IJSON_LIMIT = 2**53 - 1


def assert_ijson(value: Any, path: str = "payload") -> None:
    """Refuse a payload outside I-JSON (RFC 7493).

    A number that is not finite or whose magnitude exceeds 2^53 - 1 cannot be
    signed or verified (SEAL v1 RFC section 7.3). Raises ValueError.
    """
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or abs(value) > IJSON_LIMIT:
            raise ValueError(
                f"{path} is outside I-JSON: {value} is not a finite number " "within +/-(2^53-1)"
            )
    elif isinstance(value, list):
        for i, item in enumerate(value):
            assert_ijson(item, f"{path}[{i}]")
    elif isinstance(value, dict):
        for k, v in value.items():
            assert_ijson(v, f"{path}.{k}")


def canonicalize(value: Any) -> bytes:
    """The JSON Canonicalization Scheme (RFC 8785) serialization, as UTF-8.

    Names sorted by UTF-16 code units at every level, ECMAScript number and
    string serialization, no whitespace. Raises ValueError for a value JCS
    cannot serialize.
    """
    try:
        return rfc8785.dumps(value)
    except rfc8785.CanonicalizationError as exc:
        raise ValueError(f"JCS cannot serialize the value: {exc}") from exc


def create_canonical_message(
    security_token: str,
    payload: Dict[str, Any],
    timestamp_unix: int,
) -> bytes:
    """The bytes an envelope's signature covers (SEAL v1 RFC section 7.3).

    The JCS serialization of {payload, security_token, timestamp}, the
    timestamp in Unix seconds, as UTF-8. A payload outside I-JSON is refused
    with ValueError.
    """
    assert_ijson(payload)
    return canonicalize(
        {
            "payload": payload,
            "security_token": security_token,
            "timestamp": timestamp_unix,
        }
    )


def create_seal_envelope(
    security_token: str,
    mcp_payload: Dict[str, Any],
    private_key: Ed25519Key,
) -> Dict[str, Any]:
    """Wrap an MCP JSON-RPC payload in a SEAL Security Envelope v1."""
    utc_now = datetime.now(timezone.utc)
    timestamp_iso = utc_now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    timestamp_unix = int(utc_now.timestamp())

    canonical_bytes = create_canonical_message(
        security_token=security_token,
        payload=mcp_payload,
        timestamp_unix=timestamp_unix,
    )
    signature_b64 = private_key.sign_base64(canonical_bytes)

    return {
        "protocol": "seal/v1",
        "security_token": security_token,
        "signature": signature_b64,
        "payload": mcp_payload,
        "timestamp": timestamp_iso,
    }
