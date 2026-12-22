"""v1.15.2: one tool call makes at most CALL_MAX_RETRIES retries in all.

Each upstream request was retried up to twice on a 5xx or a connection
error, whatever the other requests of the call had seen. A call sends
up to hundreds of requests, so a failing upstream got three times the
load from each call. The retries are now counted per call.
"""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

import arcgis_hub.plugin as gis
from tests.test_resilience import LAYER, _resp, plugin  # noqa: F401


class TestRetriesAreCountedPerCall:
    @pytest.mark.asyncio
    async def test_many_failing_requests_share_the_retries(self, plugin):  # noqa: F811
        plugin.client.get = AsyncMock(return_value=_resp(status=503))

        async def tool(args):
            answers = await asyncio.gather(
                *(plugin._send("get", f"{LAYER}/query") for _ in range(10))
            )
            assert all(r.status_code == 503 for r in answers)
            return "ok", {}

        plugin._find_gis_content = tool
        await plugin.execute_tool("find_gis_content", {"query": "x"})
        # Ten requests and three retries, not thirty attempts.
        assert plugin.client.get.await_count == 10 + plugin.CALL_MAX_RETRIES

    @pytest.mark.asyncio
    async def test_requests_one_after_another_share_them_too(self, plugin):  # noqa: F811
        plugin.client.get = AsyncMock(side_effect=httpx.ConnectError(""))

        async def tool(args):
            for _ in range(5):
                with pytest.raises(RuntimeError, match="Could not reach"):
                    await plugin._send("get", LAYER)
            return "ok", {}

        plugin._find_gis_content = tool
        await plugin.execute_tool("find_gis_content", {"query": "x"})
        assert plugin.client.get.await_count == 5 + plugin.CALL_MAX_RETRIES

    @pytest.mark.asyncio
    async def test_a_passing_failure_is_still_retried(self, plugin):  # noqa: F811
        good = _resp({"ok": True})
        plugin.client.get = AsyncMock(side_effect=[_resp(status=502), good])

        async def tool(args):
            assert await plugin._send("get", LAYER) is good
            return "ok", {}

        plugin._find_gis_content = tool
        await plugin.execute_tool("find_gis_content", {"query": "x"})
        assert plugin.client.get.await_count == 2

    @pytest.mark.asyncio
    async def test_the_next_call_starts_from_zero(self, plugin):  # noqa: F811
        plugin.client.get = AsyncMock(return_value=_resp(status=503))

        async def tool(args):
            await plugin._send("get", LAYER)
            return "ok", {}

        plugin._find_gis_content = tool
        for _ in range(3):
            await plugin.execute_tool("find_gis_content", {"query": "x"})
        assert plugin.client.get.await_count == 3 * plugin.ARCGIS_MAX_ATTEMPTS
        assert gis._call_retries.get() is None

    @pytest.mark.asyncio
    async def test_json_retries_count_against_the_same_cap(self, plugin):  # noqa: F811
        plugin.client.get = AsyncMock(
            return_value=_resp({"error": {"code": 503, "message": ""}})
        )

        async def tool(args):
            for _ in range(4):
                with pytest.raises(Exception):
                    await plugin._request_json_with_retry(f"{LAYER}/query")
            return "ok", {}

        plugin._find_gis_content = tool
        await plugin.execute_tool("find_gis_content", {"query": "x"})
        assert plugin.client.get.await_count == 4 + plugin.CALL_MAX_RETRIES
