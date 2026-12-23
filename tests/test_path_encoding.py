# SPDX-License-Identifier: AGPL-3.0-only
# Copyright 2026 100monkeys.ai
"""aegis-architecture ITEM-317: a name, id or path the caller passes is put in
the route encoded, so an untrusted value cannot steer the call to another
endpoint, add a query or a fragment, or climb out of its route."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from aegis.client import AegisClient


def make_client() -> AegisClient:
    client = AegisClient(base_url="http://localhost:8088", bearer_token="tok")
    client._ensure_token = AsyncMock()  # type: ignore[method-assign]
    response = MagicMock()
    response.json.return_value = {}
    response.raise_for_status = MagicMock()
    response.content = b""
    for verb in ("get", "post", "put", "patch", "delete"):
        setattr(client._http_client, verb, AsyncMock(return_value=response))
    return client


def first_path(mock: AsyncMock) -> str:
    return str(mock.call_args_list[0].args[0])


@pytest.mark.asyncio
async def test_a_workflow_name_cannot_climb_to_another_route():
    client = make_client()
    try:
        await client.delete_workflow("../agents/x")
    except Exception:
        pass
    assert first_path(client._http_client.delete) == "/v1/workflows/..%2Fagents%2Fx"


@pytest.mark.asyncio
async def test_a_name_cannot_add_a_query_or_a_fragment():
    client = make_client()
    try:
        await client.get_workflow("a?scope=global#f")
    except Exception:
        pass
    assert first_path(client._http_client.get) == "/v1/workflows/a%3Fscope%3Dglobal%23f"


@pytest.mark.asyncio
async def test_an_agent_id_is_one_segment():
    client = make_client()
    try:
        await client.get_agent("x/../../admin")
    except Exception:
        pass
    assert first_path(client._http_client.get) == "/v1/agents/x%2F..%2F..%2Fadmin"


@pytest.mark.asyncio
async def test_an_execution_file_path_keeps_its_folders_encoded():
    client = make_client()
    await client.get_execution_file("e1", "out/a b?.txt")
    assert first_path(client._http_client.get) == "/v1/executions/e1/files/out/a%20b%3F.txt"


@pytest.mark.asyncio
async def test_a_path_that_climbs_is_refused_before_any_request():
    client = make_client()
    with pytest.raises(ValueError):
        await client.get_execution_file("e1", "../../secret")
    with pytest.raises(ValueError):
        await client.delete_secret("app/../other")
    with pytest.raises(ValueError):
        await client.get_secret("app//x")
    client._http_client.get.assert_not_called()
    client._http_client.delete.assert_not_called()
