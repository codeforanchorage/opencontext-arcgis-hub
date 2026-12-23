"""v1.15.4: the spanning tool counts the distinct values before it reads
the polygons.

v1.15.1 refused a classification field with more values than the tool
will query, but only after reading up to 5,000 polygons with their
geometry: a refused call still took about 12 seconds. Where the service
can count distinct values, the refusal now costs one small request.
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

COUNTING_META = dict(
    CLS_META, advancedQueryCapabilities={"supportsCountDistinct": True}
)
POLYS = [
    {"geometry": _box(i, 0, i + 1, 1), "properties": {"ZONE": f"Z{i}"}}
    for i in range(3)
]


async def _run(plugin, count_answer, cls_meta=COUNTING_META):  # noqa: F811
    """Run the tool. Returns (result or exception, the distinct-count
    requests, the polygon-fetch mock, the spatial queries sent)."""
    counts, spatial = [], []

    async def fake_get(url, params=None, **kw):
        params = params or {}
        if params.get("returnExtentOnly"):
            return _response(EXTENT)
        if params.get("returnDistinctValues"):
            counts.append((url, params))
            return _response(count_answer)
        return _response({"features": []})

    async def fake_post(url, data=None, **kw):
        data = data or {}
        if data.get("geometry"):
            spatial.append(data)
            return _response({"objectIds": [7]})
        if data.get("returnIdsOnly"):
            return _response({"objectIds": [7, 8]})
        return _response(
            {"features": [{"attributes": {"OBJECTID": 7, "Parcel_ID": "1"}}]}
        )

    fetch = AsyncMock(return_value=POLYS)
    with patch.object(
        plugin, "_resolve_layer_url",
        AsyncMock(side_effect=["https://x/src/0", "https://x/cls/0"]),
    ), patch.object(
        plugin, "_fetch_layer_meta",
        AsyncMock(side_effect=[cls_meta, SRC_META]),
    ), patch.object(
        plugin, "_get_record_count", AsyncMock(side_effect=[2, None])
    ), patch.object(plugin, "_paged_geojson_fetch", fetch):
        plugin.client = Mock()
        plugin.client.get = fake_get
        plugin.client.post = fake_post
        try:
            out = await plugin._find_features_spanning_classifications(
                dict(ARGS)
            )
        except Exception as exc:  # returned for the caller to inspect
            out = exc
    return out, counts, fetch, spatial


class TestTooManyValuesIsRefusedBeforeTheFetch:
    @pytest.mark.asyncio
    async def test_no_polygon_is_read(self, plugin):  # noqa: F811
        out, counts, fetch, spatial = await _run(plugin, {"count": 4986})
        assert isinstance(out, ToolInputError), out
        assert "4,986 distinct" in str(out) and "ZONE" in str(out)
        assert len(counts) == 1
        fetch.assert_not_awaited()
        assert spatial == []

    @pytest.mark.asyncio
    async def test_the_count_is_of_the_polygons_the_fetch_would_read(
        self, plugin  # noqa: F811
    ):
        _, counts, _, _ = await _run(plugin, {"count": 4986})
        url, params = counts[0]
        assert url == "https://x/cls/0/query"
        assert params["outFields"] == "ZONE"
        assert params["returnCountOnly"] == "true"
        assert params["returnGeometry"] == "false"
        assert params["where"] == "1=1"
        # the same bounding box the polygon fetch is limited to
        assert params["geometryType"] == "esriGeometryEnvelope"
        assert params["geometry"]


class TestTheCallGoesOnOtherwise:
    @pytest.mark.asyncio
    async def test_a_count_under_the_cap(self, plugin):  # noqa: F811
        out, counts, fetch, spatial = await _run(plugin, {"count": 3})
        assert not isinstance(out, Exception), out
        assert len(counts) == 1
        fetch.assert_awaited_once()
        assert len(spatial) >= 3

    @pytest.mark.asyncio
    async def test_one_over_the_cap_may_be_a_null(self, plugin):  # noqa: F811
        out, _, fetch, _ = await _run(
            plugin, {"count": plugin.SPANNING_MAX_VALUES + 1}
        )
        assert not isinstance(out, Exception), out
        fetch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_two_over_the_cap_is_refused(self, plugin):  # noqa: F811
        out, _, fetch, _ = await _run(
            plugin, {"count": plugin.SPANNING_MAX_VALUES + 2}
        )
        assert isinstance(out, ToolInputError), out
        fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_count_the_service_does_not_give(self, plugin):  # noqa: F811
        out, counts, fetch, _ = await _run(
            plugin, {"error": {"code": 400, "message": "no"}}
        )
        assert not isinstance(out, Exception), out
        assert len(counts) == 1
        fetch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_service_that_cannot_count_is_not_asked(
        self, plugin  # noqa: F811
    ):
        out, counts, fetch, _ = await _run(
            plugin, {"count": 4986}, cls_meta=CLS_META
        )
        assert not isinstance(out, Exception), out
        assert counts == []
        fetch.assert_awaited_once()
