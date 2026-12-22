"""v1.15.3: a service with no layer 0 says which layers it has.

The tools read layer 0 unless told otherwise. Anchorage's People Mover
bus routes service holds layer 14 only, and a spatial_query_point on it
answered with ArcGIS's own "The requested layer (layerId: 0) was not
found." and no word on which layers exist (logs of 2026-12-22). A
query of the same layer answers just "Invalid URL".
"""

from unittest.mock import AsyncMock

import pytest

from core.interfaces import ToolInputError
from tests.test_resilience import _resp, plugin  # noqa: F401

ROOT = (
    "https://services2.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/services/"
    "Bus_Stops_Hosted/FeatureServer"
)
MISSING = {
    "error": {
        "code": 400,
        "message": "The requested layer (layerId: 0) was not found.",
        "details": [],
    }
}
SERVICE = {
    "layers": [{"id": 14, "name": "Bus Stops"}, {"id": 15, "name": "Routes"}],
    "tables": [],
}


def _serve(plugin, root=SERVICE):  # noqa: F811
    async def get(url, params=None, **kw):
        if url == ROOT:
            if isinstance(root, Exception):
                raise root
            return _resp(root)
        return _resp(MISSING)

    plugin.client.get = AsyncMock(side_effect=get)
    plugin.client.post = AsyncMock(return_value=_resp(MISSING))


class TestMissingLayerNamesTheLayers:
    @pytest.mark.asyncio
    async def test_metadata_read(self, plugin):  # noqa: F811
        _serve(plugin)
        with pytest.raises(ToolInputError) as err:
            await plugin._get_meta_json(f"{ROOT}/0")
        text = str(err.value)
        assert "layer_index 0 does not exist" in text
        assert "14 (Bus Stops)" in text and "15 (Routes)" in text
        assert "layer_index" in text

    @pytest.mark.asyncio
    async def test_query(self, plugin):  # noqa: F811
        _serve(plugin)
        with pytest.raises(ToolInputError, match="14 .Bus Stops."):
            await plugin._request_json_with_retry(f"{ROOT}/0/query")

    @pytest.mark.asyncio
    async def test_reason_in_details_only(self, plugin):  # noqa: F811
        _serve(plugin)
        plugin.client.get = AsyncMock(
            side_effect=lambda url, **kw: _resp(
                SERVICE
                if url == ROOT
                else {
                    "error": {
                        "code": 400,
                        "message": "",
                        "details": [
                            "The requested layer (layerId: 0) was not found."
                        ],
                    }
                }
            )
        )
        with pytest.raises(ToolInputError, match="layer_index"):
            await plugin._get_meta_json(f"{ROOT}/0")

    @pytest.mark.asyncio
    async def test_unreadable_service_keeps_the_upstream_error(self, plugin):  # noqa: F811
        _serve(plugin, root=RuntimeError("down"))
        with pytest.raises(RuntimeError, match="was not found") as err:
            await plugin._get_meta_json(f"{ROOT}/0")
        assert not isinstance(err.value, ToolInputError)

    @pytest.mark.asyncio
    async def test_another_error_is_unchanged(self, plugin):  # noqa: F811
        plugin.client.get = AsyncMock(
            return_value=_resp(
                {"error": {"code": 400, "message": "Invalid URL"}}
            )
        )
        with pytest.raises(RuntimeError, match="Invalid URL") as err:
            await plugin._get_meta_json(f"{ROOT}/0")
        assert not isinstance(err.value, ToolInputError)

    @pytest.mark.asyncio
    async def test_query_answering_invalid_url(self, plugin):  # noqa: F811
        _serve(plugin)
        plugin.client.get = AsyncMock(
            side_effect=lambda url, **kw: _resp(
                SERVICE
                if url == ROOT
                else {"error": {"code": 400, "message": "Invalid URL"}}
            )
        )
        with pytest.raises(ToolInputError, match="14 .Bus Stops."):
            await plugin._request_json_with_retry(f"{ROOT}/0/query")

    @pytest.mark.asyncio
    async def test_invalid_url_on_a_layer_that_exists_is_unchanged(self, plugin):  # noqa: F811
        plugin.client.get = AsyncMock(
            side_effect=lambda url, **kw: _resp(
                SERVICE
                if url == ROOT
                else {"error": {"code": 400, "message": "Invalid URL"}}
            )
        )
        with pytest.raises(RuntimeError, match="Invalid URL") as err:
            await plugin._request_json_with_retry(f"{ROOT}/14/query")
        assert not isinstance(err.value, ToolInputError)

    @pytest.mark.asyncio
    async def test_a_listed_layer_reported_missing_says_try_again(self, plugin):  # noqa: F811
        _serve(plugin, root={"layers": [{"id": 0, "name": "Bus Stops"}]})
        with pytest.raises(RuntimeError, match="try again") as err:
            await plugin._get_meta_json(f"{ROOT}/0")
        assert not isinstance(err.value, ToolInputError)
