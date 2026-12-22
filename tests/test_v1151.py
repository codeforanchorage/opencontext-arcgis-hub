"""v1.15.1: the spanning tool bounds the queries one call can send.

It sends one spatial query per distinct classification value, and a
query per polygon for a value too large to send whole. A field with a
value per polygon (an id) made one call send thousands of queries to
the upstream, and a rate-limit answer did not stop the ones waiting.
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.interfaces import ToolInputError
from tests.test_spanning_classification_extent import (
    ARGS,
    CLS_META,
    EXTENT,
    SRC_META,
    _box,
    _response,
    plugin,  # noqa: F401  (fixture)
)


def _polys(n):
    return [
        {"geometry": _box(i, 0, i + 1, 1), "properties": {"ZONE": f"Z{i}"}}
        for i in range(n)
    ]


async def _run(plugin, polys, spatial_answer=None):  # noqa: F811
    """Run the tool; returns (result or exception, spatial query count)."""
    sent = []

    async def fake_get(url, params=None, **kw):
        if (params or {}).get("returnExtentOnly"):
            return _response(EXTENT)
        return _response({"features": []})

    async def fake_post(url, data=None, **kw):
        data = data or {}
        if data.get("geometry"):
            sent.append(data)
            return _response(spatial_answer or {"objectIds": [7]})
        if data.get("returnIdsOnly"):
            return _response({"objectIds": [7, 8]})
        return _response(
            {"features": [{"attributes": {"OBJECTID": 7, "Parcel_ID": "1"}}]}
        )

    with patch.object(
        plugin, "_resolve_layer_url",
        AsyncMock(side_effect=["https://x/src/0", "https://x/cls/0"]),
    ), patch.object(
        plugin, "_fetch_layer_meta",
        AsyncMock(side_effect=[CLS_META, SRC_META]),
    ), patch.object(
        plugin, "_get_record_count", AsyncMock(side_effect=[2, None])
    ), patch.object(
        plugin, "_paged_geojson_fetch", AsyncMock(return_value=polys)
    ):
        plugin.client = Mock()
        plugin.client.get = fake_get
        plugin.client.post = fake_post
        try:
            out = await plugin._find_features_spanning_classifications(
                dict(ARGS)
            )
        except Exception as exc:  # returned for the caller to inspect
            out = exc
    return out, len(sent)


def _skip_caveat(out):
    assert not isinstance(out, Exception), out
    return next(
        c for c in out[1]["caveats"]
        if c["code"] == "classification_polygons_skipped"
    )


class TestTooManyValuesIsRefused:
    @pytest.mark.asyncio
    async def test_more_values_than_the_cap_sends_no_query(self, plugin):  # noqa: F811
        out, sent = await _run(
            plugin, _polys(plugin.SPANNING_MAX_VALUES + 1)
        )
        assert isinstance(out, ToolInputError), out
        assert "distinct" in str(out) and "ZONE" in str(out)
        assert sent == 0

    @pytest.mark.asyncio
    async def test_the_cap_itself_is_allowed(self, plugin):  # noqa: F811
        plugin.SPANNING_MAX_VALUES = 4
        out, sent = await _run(plugin, _polys(4))
        assert not isinstance(out, Exception), out
        assert sent >= 4


class TestQueryCeiling:
    @pytest.mark.asyncio
    async def test_no_more_than_the_ceiling_is_sent(self, plugin):  # noqa: F811
        plugin.SPANNING_MAX_QUERIES = 3
        out, sent = await _run(plugin, _polys(6))
        assert sent == 3
        caveat = _skip_caveat(out)
        assert caveat["count"] >= 3
        assert "limit of 3 spatial queries" in caveat["message"]
        assert "limit of 3 spatial queries" in out[0]

    @pytest.mark.asyncio
    async def test_under_the_ceiling_nothing_is_skipped(self, plugin):  # noqa: F811
        out, sent = await _run(plugin, _polys(6))
        assert not isinstance(out, Exception), out
        assert not [
            c for c in out[1].get("caveats", [])
            if c["code"] == "classification_polygons_skipped"
        ]


class TestRateLimitStopsTheRest:
    @pytest.mark.asyncio
    async def test_queries_waiting_are_not_sent(self, plugin):  # noqa: F811
        plugin.SPANNING_QUERY_CONCURRENCY = 1
        out, sent = await _run(
            plugin,
            _polys(8),
            spatial_answer={
                "error": {"code": 429, "message": "Too many requests"}
            },
        )
        assert sent == 1
        caveat = _skip_caveat(out)
        assert caveat["count"] == 8
        assert "rate limit" in caveat["message"]
