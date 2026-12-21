"""Tests for Anchorage GIS plugin.

Verifies plugin initialization, tool definitions, tool execution,
error handling, and data formatting.
"""

import pytest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from pydantic import ValidationError

from core.interfaces import ToolInputError

from arcgis_hub.where_validator import WhereValidator

from tests.profile import ExampleConfig, ExamplePlugin


@pytest.fixture
def anchorage_config():
    """Standard Anchorage GIS plugin configuration."""
    return {
        "portal_base_url": "https://muniorg.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "c34ed10758ec4f4eb8aa6826ee5be3ff",
        "org_id": "Ce3DhLRthdwbHlfF",
        "city_name": "Municipality of Anchorage",
        "gallery_url": (
            "https://muniorg.maps.arcgis.com/apps/instant/filtergallery/"
            "index.html?appid=4dac7569f1cc4beb9f22ce168c899a30"
        ),
        "timeout": 30,
    }


# ── Plugin attributes ──────────────────────────────────────────────────


# ── Initialization ─────────────────────────────────────────────────────


class TestInitialization:
    @pytest.mark.asyncio
    async def test_initialize_success(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.raise_for_status = Mock()
            mock_response.json.return_value = {"results": []}
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client_class.return_value = mock_client

            result = await plugin.initialize()

            assert result is True
            assert plugin._initialized is True
            # No portal call at startup, and idle connections are kept.
            mock_client.get.assert_not_awaited()
            limits = mock_client_class.call_args.kwargs["limits"]
            assert limits.keepalive_expiry == 60.0

    @pytest.mark.asyncio
    async def test_initialize_with_portal_check(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.CHECK_PORTAL_AT_STARTUP = True

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_response = Mock()
            mock_response.raise_for_status = Mock()
            mock_response.json.return_value = {"results": []}
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client_class.return_value = mock_client

            assert await plugin.initialize() is True
            mock_client.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_initialize_failure(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.CHECK_PORTAL_AT_STARTUP = True

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_client.get = AsyncMock(
                side_effect=httpx.ConnectError("Connection refused")
            )
            mock_client_class.return_value = mock_client

            result = await plugin.initialize()

            assert result is False
            assert plugin._initialized is False

    @pytest.mark.asyncio
    async def test_initialize_portal_error(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.CHECK_PORTAL_AT_STARTUP = True

        with patch("httpx.AsyncClient") as mock_client_class:
            mock_client = AsyncMock()
            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.raise_for_status = Mock()
            mock_response.json.return_value = {
                "error": {"message": "Invalid org ID"}
            }
            mock_client.get = AsyncMock(return_value=mock_response)
            mock_client_class.return_value = mock_client

            result = await plugin.initialize()

            assert result is False


# ── get_tools ──────────────────────────────────────────────────────────


class TestGetTools:

    def test_most_tools_include_city_name(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        tools = plugin.get_tools()

        # Most tools include city name; schema tools are generic
        city_tools = [
            t for t in tools if "Municipality of Anchorage" in t.description
        ]
        assert len(city_tools) >= 5

    def test_all_tools_marked_read_only(self, anchorage_config):
        """Every tool in this read-only plugin advertises readOnlyHint so
        clients (e.g. M365 Copilot) can skip per-call confirmation."""
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        tools = plugin.get_tools()

        assert tools, "expected at least one tool"
        for t in tools:
            assert t.annotations is not None, f"{t.name} missing annotations"
            assert t.annotations.get("readOnlyHint") is True, t.name
            assert t.annotations.get("openWorldHint") is True, t.name
            # idempotentHint is documented as meaningful only when
            # readOnlyHint is false, so it must not be advertised here.
            assert "idempotentHint" not in t.annotations, t.name

    def test_every_tool_has_a_title(self, anchorage_config):
        """`title` is the display name clients show instead of the prefixed
        wire name. A tool added without an entry in TOOL_TITLES would fall
        back to that identifier silently, so fail loudly instead."""
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        tools = plugin.get_tools()

        assert tools, "expected at least one tool"
        for t in tools:
            assert t.title, f"{t.name} has no title (add it to TOOL_TITLES)"

        # And no stale keys left behind by a renamed or removed tool.
        stale = set(ExamplePlugin.TOOL_TITLES) - {t.name for t in tools}
        assert not stale, f"TOOL_TITLES has entries for missing tools: {stale}"


# ── execute_tool ───────────────────────────────────────────────────────


class TestExecuteTool:
    @pytest.mark.asyncio
    async def test_execute_tool_unknown(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        result = await plugin.execute_tool("unknown_tool", {})

        assert result.success is False
        assert "Unknown tool" in result.error_message

    @pytest.mark.asyncio
    async def test_execute_find_gis_content(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin,
            "_search_gallery",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "abc123",
                    "title": "Flood Zone Map",
                    "type": "Web Mapping Application",
                    "snippet": "Shows flood zones",
                    "tags": ["flood"],
                    "url": "https://example.com/app",
                }
            ],
        ), patch.object(
            plugin,
            "_search_org_layers",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result = await plugin.execute_tool(
                "find_gis_content", {"topic": "flood"}
            )

        assert result.success is True
        assert len(result.content) > 0
        assert "Flood Zone Map" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_execute_browse_gallery(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin,
            "_search_gallery",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "abc123",
                    "title": "Trails Map",
                    "type": "Dashboard",
                    "snippet": "Shows trails",
                    "tags": ["trails"],
                    "url": "",
                }
            ],
        ):
            result = await plugin.execute_tool(
                "browse_gallery", {"keyword": "trails"}
            )

        assert result.success is True
        assert "Trails Map" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_execute_get_item_details(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "id": "abc123",
                "title": "Zoning Map",
                "type": "Feature Service",
                "snippet": "Zoning info",
                "description": "Full zoning description",
                "tags": ["zoning"],
                "owner": "gis_admin",
                "access": "public",
                "numViews": 500,
                "created": 1700000000000,
                "modified": 1700000000000,
                "url": "https://example.com/FeatureServer",
            },
        ):
            result = await plugin.execute_tool(
                "get_item_details", {"item_id": "abc123"}
            )

        assert result.success is True
        assert "Zoning Map" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_execute_get_item_details_missing_id(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        result = await plugin.execute_tool("get_item_details", {})

        assert result.success is False
        assert "item_id is required" in result.error_message

    @pytest.mark.asyncio
    async def test_execute_search_spatial_layers(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin,
            "_search_org_layers",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "def456",
                    "title": "Parcels",
                    "type": "Feature Service",
                    "snippet": "Parcel data",
                    "tags": ["parcels"],
                    "url": "https://example.com/FeatureServer",
                }
            ],
        ):
            result = await plugin.execute_tool(
                "search_spatial_layers", {"query": "parcels"}
            )

        assert result.success is True
        assert "Parcels" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_layer_section_splits_queryable_from_other(
        self, anchorage_config
    ):
        # Regression for the trails search where the model picked a
        # non-queryable Web Map. Subdivide the layers block so Feature
        # /Map Services appear under a clear QUERYABLE header above
        # Web Maps and downloadable data.
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin, "_search_gallery", new_callable=AsyncMock,
            return_value=[],
        ), patch.object(
            plugin,
            "_search_org_layers",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "1" * 32,
                    "title": "Trails Web Map",
                    "type": "Web Map",
                    "tags": [],
                    "url": "",
                },
                {
                    "id": "2" * 32,
                    "title": "ParksRec_Trails_Merged",
                    "type": "Feature Service",
                    "tags": [],
                    "url": "",
                },
                {
                    "id": "3" * 32,
                    "title": "Trail Downloads",
                    "type": "GeoJSON",
                    "tags": [],
                    "url": "",
                },
            ],
        ):
            result = await plugin.execute_tool(
                "find_gis_content", {"topic": "trails"}
            )

        text = result.content[0]["text"]
        assert "QUERYABLE" in text
        assert "OTHER" in text
        # Feature Service must appear before the Web Map and GeoJSON
        # (Esri's relevance order is preserved within each subsection,
        # but the subsection split puts queryable items physically
        # above non-queryable ones in the rendered text).
        fs_pos = text.index("ParksRec_Trails_Merged")
        wm_pos = text.index("Trails Web Map")
        gj_pos = text.index("Trail Downloads")
        assert fs_pos < wm_pos
        assert fs_pos < gj_pos
        # Single queryable layer → no ambiguity warning shown.
        assert "AMBIGUITY WARNING" not in text

    @pytest.mark.asyncio
    async def test_ambiguity_warning_when_multiple_queryable(
        self, anchorage_config
    ):
        # Regression for the trails count: ParksRec_Trails_Merged
        # (1,123) and ADNR_USFS_Trails_Hosted (124) are both valid
        # answers to "how many trails in Anchorage?". When multiple
        # queryable layers match the topic, surface a warning so the
        # model reports a breakdown or asks the user instead of
        # silently picking the first one.
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin, "_search_gallery", new_callable=AsyncMock,
            return_value=[],
        ), patch.object(
            plugin,
            "_search_org_layers",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "a" * 32,
                    "title": "ADNR_USFS_Trails_Hosted",
                    "type": "Feature Service",
                    "tags": [],
                    "url": "",
                },
                {
                    "id": "b" * 32,
                    "title": "ParksRec_Trails_Merged",
                    "type": "Feature Service",
                    "tags": [],
                    "url": "",
                },
                {
                    "id": "c" * 32,
                    "title": "NordicTrails",
                    "type": "Feature Service",
                    "tags": [],
                    "url": "",
                },
            ],
        ):
            result = await plugin.execute_tool(
                "find_gis_content", {"topic": "trails"}
            )

        text = result.content[0]["text"]
        assert "AMBIGUITY WARNING" in text
        # Warning must appear before the layer entries, not after.
        assert text.index("AMBIGUITY WARNING") < text.index(
            "ADNR_USFS_Trails_Hosted"
        )

    @pytest.mark.asyncio
    async def test_execute_search_spatial_layers_missing_query(
        self, anchorage_config
    ):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        result = await plugin.execute_tool("search_spatial_layers", {})

        assert result.success is False
        assert "query is required" in result.error_message

    @pytest.mark.asyncio
    async def test_execute_query_data(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with (
            patch.object(
                plugin,
                "get_dataset",
                new_callable=AsyncMock,
                return_value={
                    "url": "https://example.com/FeatureServer",
                    "type": "Feature Service",
                },
            ),
            patch.object(
                plugin,
                "query_data",
                new_callable=AsyncMock,
                return_value=[{"name": "Park A", "status": "Open"}],
            ),
            patch.object(
                plugin,
                "_get_record_count",
                new_callable=AsyncMock,
                return_value=42,
            ),
        ):
            result = await plugin.execute_tool(
                "query_data", {"item_id": "abc123"}
            )

        assert result.success is True
        assert "Park A" in result.content[0]["text"]
        assert "42" in result.content[0]["text"]


# ── query_data two-hop resolution ─────────────────────────────────────


class TestQueryDataTwoHop:
    @pytest.mark.asyncio
    async def test_query_data_resolves_service_url(self, anchorage_config):
        """Verify query_data calls get_dataset first, then queries the service."""
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        mock_client = AsyncMock()

        # Mock the Feature Service query response
        mock_query_response = Mock()
        mock_query_response.status_code = 200
        mock_query_response.raise_for_status = Mock()
        mock_query_response.headers = {"content-type": "application/json"}
        mock_query_response.json.return_value = {
            "features": [
                {"attributes": {"name": "Park A", "status": "Open"}},
            ]
        }
        mock_client.get = AsyncMock(return_value=mock_query_response)
        plugin.client = mock_client

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "id": "abc123",
                "title": "Parks",
                "type": "Feature Service",
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            },
        ) as mock_get_dataset:
            records = await plugin.query_data("abc123", {"where": "1=1"}, 100)

        mock_get_dataset.assert_called_once_with("abc123")
        mock_client.get.assert_called_once()
        call_args = mock_client.get.call_args
        assert "/query" in call_args[0][0]
        assert len(records) == 1
        assert records[0]["name"] == "Park A"

    @pytest.mark.asyncio
    async def test_query_data_return_geometry_true(self, anchorage_config):
        """return_geometry=True switches to f=geojson, pins outSR=4326,
        simplifies, and attaches GeoJSON geometry to each record."""
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        mock_client = AsyncMock()
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.raise_for_status = Mock()
        mock_response.headers = {"content-type": "application/json"}
        # f=geojson response shape: FeatureCollection
        mock_response.json.return_value = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Kincaid Park"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[-149.9, 61.1], [-149.8, 61.1],
                             [-149.8, 61.2], [-149.9, 61.1]]
                        ],
                    },
                },
            ],
        }
        mock_client.get = AsyncMock(return_value=mock_response)
        plugin.client = mock_client

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "id": "abc123",
                "title": "Parks",
                "type": "Feature Service",
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            },
        ):
            records = await plugin.query_data(
                "abc123",
                {"where": "1=1"},
                100,
                return_geometry=True,
            )

        # Params sent to ArcGIS must reflect geojson + simplification
        params = mock_client.get.call_args.kwargs["params"]
        assert params["f"] == "geojson"
        assert params["returnGeometry"] == "true"
        assert params["outSR"] == "4326"
        assert "maxAllowableOffset" in params
        # limit cap: 100 requested but geometry mode caps at 50
        assert params["resultRecordCount"] == 50

        # Returned record merges properties with __geometry__ key
        assert len(records) == 1
        assert records[0]["name"] == "Kincaid Park"
        assert records[0]["__geometry__"]["type"] == "Polygon"

    @pytest.mark.asyncio
    async def test_query_data_default_no_geometry(self, anchorage_config):
        """Default (return_geometry=False) still uses f=json and returns
        flat attribute dicts — backward compatibility."""
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        mock_client = AsyncMock()
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.raise_for_status = Mock()
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {
            "features": [{"attributes": {"name": "Park A"}}]
        }
        mock_client.get = AsyncMock(return_value=mock_response)
        plugin.client = mock_client

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "type": "Feature Service",
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            },
        ):
            records = await plugin.query_data(
                "abc123", {"where": "1=1"}, 100
            )

        params = mock_client.get.call_args.kwargs["params"]
        assert params["f"] == "json"
        assert params["returnGeometry"] == "false"
        assert "outSR" not in params
        assert "maxAllowableOffset" not in params
        assert params["resultRecordCount"] == 100

        assert records == [{"name": "Park A"}]
        assert "__geometry__" not in records[0]

    @pytest.mark.asyncio
    async def test_query_data_auto_appends_layer_index(self, anchorage_config):
        """When service_url ends with /FeatureServer (no layer), /0 is appended."""
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        mock_client = AsyncMock()
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.raise_for_status = Mock()
        mock_response.headers = {"content-type": "application/json"}
        mock_response.json.return_value = {
            "features": [{"attributes": {"name": "Trail X"}}]
        }
        mock_client.get = AsyncMock(return_value=mock_response)
        plugin.client = mock_client

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "id": "abc123",
                "title": "Trails",
                "type": "Feature Service",
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer",
            },
        ):
            records = await plugin.query_data("abc123", {"where": "1=1"}, 100)

        url_called = mock_client.get.call_args[0][0]
        assert "/FeatureServer/0/query" in url_called
        assert len(records) == 1


# ── spatial_query_point ────────────────────────────────────────────────


def _spatial_client_mock(layer_meta, query_features):
    """Build a mock httpx client that returns layer metadata on the
    first GET (the service root) and query features on the second GET
    (the /query endpoint). Both responses are JSON."""
    meta_resp = Mock()
    meta_resp.status_code = 200
    meta_resp.raise_for_status = Mock()
    meta_resp.headers = {"content-type": "application/json"}
    meta_resp.json.return_value = layer_meta

    query_resp = Mock()
    query_resp.status_code = 200
    query_resp.raise_for_status = Mock()
    query_resp.headers = {"content-type": "application/json"}
    query_resp.json.return_value = {"features": query_features}

    client = AsyncMock()
    client.get = AsyncMock(side_effect=[meta_resp, query_resp])
    return client


class TestSpatialQueryPoint:
    @pytest.mark.asyncio
    async def test_point_in_polygon_happy_path(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        plugin.client = _spatial_client_mock(
            layer_meta={
                "geometryType": "esriGeometryPolygon",
                "name": "Parks",
                "fields": [],
            },
            query_features=[
                {"attributes": {"name": "Kincaid Park", "acres": 1517}},
            ],
        )

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "id": "abc123",
                "title": "Parks",
                "type": "Feature Service",
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            },
        ):
            records = await plugin.spatial_query_point(
                "abc123", lon=-149.9003, lat=61.2181
            )

        assert len(records) == 1
        assert records[0]["name"] == "Kincaid Park"

        # Verify the query call pinned inSR=4326, used point geometry,
        # and suppressed geometry output.
        query_call = plugin.client.get.call_args_list[1]
        params = query_call.kwargs["params"]
        assert params["geometry"] == "-149.9003,61.2181"
        assert params["geometryType"] == "esriGeometryPoint"
        assert params["inSR"] == "4326"
        assert params["spatialRel"] == "esriSpatialRelIntersects"
        assert params["returnGeometry"] == "false"

    @pytest.mark.asyncio
    async def test_rejects_non_polygon_layer(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        plugin.client = _spatial_client_mock(
            layer_meta={
                "geometryType": "esriGeometryPoint",
                "name": "Fire Hydrants",
                "fields": [],
            },
            query_features=[],
        )

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "id": "abc123",
                "title": "Hydrants",
                "type": "Feature Service",
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            },
        ):
            with pytest.raises(ValueError, match="polygon layer"):
                await plugin.spatial_query_point(
                    "abc123", lon=-149.9, lat=61.2
                )

    @pytest.mark.asyncio
    async def test_rejects_out_of_range_lon(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        plugin.client = AsyncMock()

        with pytest.raises(ValueError, match="lon out of range"):
            await plugin.spatial_query_point(
                "abc123", lon=200.0, lat=61.2
            )

    @pytest.mark.asyncio
    async def test_rejects_out_of_range_lat(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        plugin.client = AsyncMock()

        with pytest.raises(ValueError, match="lat out of range"):
            await plugin.spatial_query_point(
                "abc123", lon=-149.9, lat=95.0
            )

    @pytest.mark.asyncio
    async def test_rejects_non_numeric_coords(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        plugin.client = AsyncMock()

        with pytest.raises(ValueError, match="numeric"):
            await plugin.spatial_query_point(
                "abc123", lon="not-a-number", lat=61.2
            )

    @pytest.mark.asyncio
    async def test_execute_tool_spatial_query_point(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        with patch.object(
            plugin,
            "spatial_query_point",
            new_callable=AsyncMock,
            return_value=[{"name": "Kincaid Park"}],
        ) as mock_method:
            result = await plugin.execute_tool(
                "spatial_query_point",
                {
                    "item_id": "abc123",
                    "lon": -149.9003,
                    "lat": 61.2181,
                },
            )

        assert result.success is True
        mock_method.assert_called_once()
        assert "Kincaid Park" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_execute_tool_spatial_query_missing_coords(
        self, anchorage_config
    ):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        result = await plugin.execute_tool(
            "spatial_query_point", {"item_id": "abc123"}
        )

        assert result.success is False
        assert "lon" in result.error_message


# ── Geometry helpers ───────────────────────────────────────────────────


class TestGeometryHelpers:
    # Unit square with a square hole in the middle
    SQUARE = {
        "type": "Polygon",
        "coordinates": [
            [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]],
            [[1, 1], [3, 1], [3, 3], [1, 3], [1, 1]],
        ],
    }
    # L-shape whose arithmetic centroid falls outside the polygon
    L_SHAPE = {
        "type": "Polygon",
        "coordinates": [
            [
                [0, 0],
                [4, 0],
                [4, 1],
                [1, 1],
                [1, 4],
                [0, 4],
                [0, 0],
            ]
        ],
    }

    def test_ring_contains_point_inside(self):
        ring = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]
        assert ExamplePlugin._ring_contains_point(ring, (2, 2)) is True

    def test_ring_contains_point_outside(self):
        ring = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]
        assert ExamplePlugin._ring_contains_point(ring, (5, 2)) is False

    def test_polygon_with_hole_treats_hole_as_outside(self):
        # Point inside the hole is NOT inside the polygon
        assert (
            ExamplePlugin._polygon_contains_point(
                self.SQUARE["coordinates"], (2, 2)
            )
            is False
        )
        # Point in the annulus IS inside
        assert (
            ExamplePlugin._polygon_contains_point(
                self.SQUARE["coordinates"], (0.5, 0.5)
            )
            is True
        )

    def test_multipolygon_contains_point(self):
        geom = {
            "type": "MultiPolygon",
            "coordinates": [
                [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                [[[10, 10], [11, 10], [11, 11], [10, 11], [10, 10]]],
            ],
        }
        assert ExamplePlugin._geometry_contains_point(geom, (0.5, 0.5))
        assert ExamplePlugin._geometry_contains_point(geom, (10.5, 10.5))
        assert not ExamplePlugin._geometry_contains_point(geom, (5, 5))

    def test_geometry_centroid_square(self):
        square = {
            "type": "Polygon",
            "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]],
        }
        cx, cy = ExamplePlugin._geometry_centroid(square)
        assert abs(cx - 1.0) < 1e-9
        assert abs(cy - 1.0) < 1e-9

    def test_representative_point_l_shape_is_inside(self):
        pt = ExamplePlugin._geometry_representative_point(self.L_SHAPE)
        assert pt is not None
        assert ExamplePlugin._geometry_contains_point(self.L_SHAPE, pt)

    def test_feature_to_point_uses_point_geometry_directly(self):
        geom = {"type": "Point", "coordinates": [-149.9, 61.2]}
        assert ExamplePlugin._feature_to_point(geom, "auto") == (
            -149.9,
            61.2,
        )

    def test_feature_to_point_auto_falls_back_when_centroid_outside(self):
        pt = ExamplePlugin._feature_to_point(self.L_SHAPE, "auto")
        assert pt is not None
        assert ExamplePlugin._geometry_contains_point(self.L_SHAPE, pt)

    # ── Polyline support ─────────────────────────────────────────────────

    def test_polyline_midpoint_straight_line(self):
        coords = [[0.0, 0.0], [10.0, 0.0]]
        assert ExamplePlugin._polyline_midpoint(coords) == (5.0, 0.0)

    def test_polyline_midpoint_multi_segment(self):
        # Three equal-length segments along x — midpoint is at x=1.5.
        coords = [[0.0, 0.0], [1.0, 0.0], [2.0, 0.0], [3.0, 0.0]]
        mx, my = ExamplePlugin._polyline_midpoint(coords)
        assert abs(mx - 1.5) < 1e-9
        assert abs(my) < 1e-9

    def test_polyline_midpoint_l_bend_lies_on_line(self):
        # Right-angle bend: 1 unit east, then 1 unit north. Total length 2,
        # midpoint at length 1 = exactly the corner vertex.
        coords = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]
        assert ExamplePlugin._polyline_midpoint(coords) == (1.0, 0.0)

    def test_polyline_midpoint_unequal_segments(self):
        # 9 units east, then 1 unit east. Midpoint at length 5 is on segment 1.
        coords = [[0.0, 0.0], [9.0, 0.0], [10.0, 0.0]]
        mx, my = ExamplePlugin._polyline_midpoint(coords)
        assert abs(mx - 5.0) < 1e-9
        assert abs(my) < 1e-9

    def test_polyline_centroid_straight_line(self):
        coords = [[0.0, 0.0], [4.0, 0.0]]
        cx, cy = ExamplePlugin._polyline_centroid(coords)
        assert abs(cx - 2.0) < 1e-9
        assert abs(cy) < 1e-9

    def test_polyline_centroid_l_bend_can_fall_off_line(self):
        # The whole point of having `centroid` separate from
        # `representative_point` for lines: the length-weighted centroid
        # of an L-bend sits in the corner of the L, not on the line.
        coords = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]
        cx, cy = ExamplePlugin._polyline_centroid(coords)
        # Each leg has length 10 with midpoints (5,0) and (10,5), so the
        # length-weighted centroid is (7.5, 2.5) — off both legs.
        assert abs(cx - 7.5) < 1e-9
        assert abs(cy - 2.5) < 1e-9

    def test_multilinestring_midpoint_two_disjoint_segments(self):
        # Two segments of length 4 each. Total 8, midpoint at length 4 =
        # endpoint of first sub-line.
        lines = [
            [[0.0, 0.0], [4.0, 0.0]],
            [[10.0, 10.0], [14.0, 10.0]],
        ]
        mx, my = ExamplePlugin._multilinestring_midpoint(lines)
        # At target=4, walker returns (4, 0) (end of first line).
        assert abs(mx - 4.0) < 1e-9
        assert abs(my) < 1e-9

    def test_multilinestring_midpoint_unequal_segments(self):
        # First sub-line length 2, second length 8. Total 10, midpoint at
        # length 5 falls on second sub-line at offset 3.
        lines = [
            [[0.0, 0.0], [2.0, 0.0]],
            [[10.0, 0.0], [18.0, 0.0]],
        ]
        mx, my = ExamplePlugin._multilinestring_midpoint(lines)
        assert abs(mx - 13.0) < 1e-9
        assert abs(my) < 1e-9

    def test_feature_to_point_linestring_auto_returns_midpoint(self):
        # The original bug: aggregate_by_polygon silently returned 0 source
        # features when given a polyline source layer. Auto mode now reduces
        # the line to its midpoint instead of returning None.
        geom = {
            "type": "LineString",
            "coordinates": [[0.0, 0.0], [10.0, 0.0]],
        }
        assert ExamplePlugin._feature_to_point(geom, "auto") == (5.0, 0.0)

    def test_feature_to_point_linestring_representative_point_returns_midpoint(
        self,
    ):
        geom = {
            "type": "LineString",
            "coordinates": [[0.0, 0.0], [10.0, 0.0]],
        }
        assert ExamplePlugin._feature_to_point(
            geom, "representative_point"
        ) == (5.0, 0.0)

    def test_feature_to_point_linestring_centroid_returns_length_weighted(self):
        geom = {
            "type": "LineString",
            "coordinates": [[0.0, 0.0], [4.0, 0.0]],
        }
        cx, cy = ExamplePlugin._feature_to_point(geom, "centroid")
        assert abs(cx - 2.0) < 1e-9
        assert abs(cy) < 1e-9

    def test_feature_to_point_multilinestring_auto_returns_midpoint(self):
        geom = {
            "type": "MultiLineString",
            "coordinates": [
                [[0.0, 0.0], [4.0, 0.0]],
                [[10.0, 10.0], [14.0, 10.0]],
            ],
        }
        pt = ExamplePlugin._feature_to_point(geom, "auto")
        assert pt is not None  # before the fix this was None — silent skip

    def test_feature_to_point_empty_linestring_returns_none(self):
        assert (
            ExamplePlugin._feature_to_point(
                {"type": "LineString", "coordinates": []}, "auto"
            )
            is None
        )

    def test_feature_to_point_zero_length_line_falls_back_to_first_vertex(self):
        # All vertices coincide — total length is 0. Should still return
        # a point (the shared vertex), not None.
        geom = {
            "type": "LineString",
            "coordinates": [[5.0, 7.0], [5.0, 7.0], [5.0, 7.0]],
        }
        assert ExamplePlugin._feature_to_point(geom, "auto") == (5.0, 7.0)


# ── aggregate_by_polygon ───────────────────────────────────────────────


def _ok_resp(payload):
    r = Mock()
    r.status_code = 200
    r.raise_for_status = Mock()
    r.headers = {"content-type": "application/json"}
    r.json.return_value = payload
    return r


# 32-char hex item IDs used across these tests
_SOURCE_ID = "a" * 32
_AGG_ID = "b" * 32
_CONTAINER_ID = "c" * 32


class TestAggregateByPolygon:
    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_happy_path_counts_and_sums(self, plugin):
        # Two councils side by side: Midtown [0,0]-[2,2], Fairview [2,0]-[4,2].
        agg_polygons = [
            {
                "group": "Midtown",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]
                    ],
                },
            },
            {
                "group": "Fairview",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[2, 0], [4, 0], [4, 2], [2, 2], [2, 0]]
                    ],
                },
            },
        ]
        # Source: 2 cleanups in Midtown, 1 in Fairview, 1 outside.
        source_features = [
            {
                "geometry": {"type": "Point", "coordinates": [0.5, 1]},
                "properties": {"Total_Pounds": 100},
            },
            {
                "geometry": {"type": "Point", "coordinates": [1.5, 1]},
                "properties": {"Total_Pounds": 200},
            },
            {
                "geometry": {"type": "Point", "coordinates": [3, 1]},
                "properties": {"Total_Pounds": 50},
            },
            {
                "geometry": {"type": "Point", "coordinates": [10, 10]},
                "properties": {"Total_Pounds": 999},
            },
        ]
        source_meta = {
            "geometryType": "esriGeometryPoint",
            "fields": [
                {"name": "Total_Pounds", "type": "esriFieldTypeDouble"},
                {"name": "COUNCIL", "type": "esriFieldTypeString"},
            ],
        }

        with patch.object(
            plugin,
            "_fetch_aggregation_polygons",
            new_callable=AsyncMock,
            return_value=agg_polygons,
        ), patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=source_meta,
        ), patch.object(
            plugin,
            "_paged_geojson_fetch",
            new_callable=AsyncMock,
            return_value=source_features,
        ):
            text, _ = await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "sum_fields": ["Total_Pounds"],
                }
            )

        assert "Midtown" in text and "Fairview" in text
        # Midtown: count 2, sum 300
        assert "300" in text
        # Fairview: count 1, sum 50
        # Unmatched: 1
        assert "Unmatched:** 1" in text

    @pytest.mark.asyncio
    async def test_rejects_unknown_group_field(self, plugin):
        agg_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [
                {"name": "OBJECTID", "type": "esriFieldTypeOID"},
                {"name": "DISTRICT", "type": "esriFieldTypeString"},
            ],
        }
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=agg_meta,
        ):
            with pytest.raises(ValueError, match="group_by_field"):
                await plugin._aggregate_by_polygon(
                    {
                        "source_item_id": _SOURCE_ID,
                        "aggregation_item_id": _AGG_ID,
                        "group_by_field": "NOT_A_FIELD",
                    }
                )

    @pytest.mark.asyncio
    async def test_rejects_non_numeric_sum_field(self, plugin):
        agg_polygons = [
            {
                "group": "A",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
            }
        ]
        # NAME exists but is a string → can't sum
        source_meta = {
            "geometryType": "esriGeometryPoint",
            "fields": [
                {"name": "NAME", "type": "esriFieldTypeString"},
            ],
        }
        with patch.object(
            plugin,
            "_fetch_aggregation_polygons",
            new_callable=AsyncMock,
            return_value=agg_polygons,
        ), patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=source_meta,
        ):
            with pytest.raises(ValueError, match="numeric"):
                await plugin._aggregate_by_polygon(
                    {
                        "source_item_id": _SOURCE_ID,
                        "aggregation_item_id": _AGG_ID,
                        "group_by_field": "NAME",
                        "sum_fields": ["NAME"],
                    }
                )

    @pytest.mark.asyncio
    async def test_aggregation_layer_cache_hits_on_second_call(self, plugin):
        # A single container polygon
        agg_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        features = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]
                    ],
                },
                "properties": {"COUNCIL": "Midtown"},
            }
        ]

        resolve = AsyncMock(
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0"
        )
        meta = AsyncMock(return_value=agg_meta)
        paged = AsyncMock(return_value=features)
        with patch.object(
            plugin, "_resolve_layer_url", new=resolve
        ), patch.object(
            plugin, "_fetch_layer_meta", new=meta
        ), patch.object(
            plugin, "_paged_geojson_fetch", new=paged
        ):
            r1 = await plugin._fetch_aggregation_polygons(
                _AGG_ID, "COUNCIL", "1=1"
            )
            r2 = await plugin._fetch_aggregation_polygons(
                _AGG_ID, "COUNCIL", "1=1"
            )
        assert r1 == r2
        # Second call should NOT have refetched the polygons. The layer's
        # metadata IS consulted on every call (it is cached separately):
        # its edit date is what says the cached polygons are still current.
        assert paged.await_count == 1
        assert resolve.await_count == 2
        assert meta.await_count == 2


# ── filter_by_polygon ──────────────────────────────────────────────────


class TestFilterByPolygon:
    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_zero_polygon_container_returns_error_text(self, plugin):
        container_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        plugin.client = AsyncMock()
        plugin.client.get = AsyncMock(
            return_value=_ok_resp({"count": 0})
        )
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=container_meta,
        ), patch.object(
            plugin,
            "spatial_query_polygon",
            new_callable=AsyncMock,
        ) as sqp_mock:
            text, _ = await plugin._filter_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "container_item_id": _CONTAINER_ID,
                    "container_where": "COUNCIL='Fairveiw'",
                }
            )
        assert "matched 0" in text
        assert sqp_mock.await_count == 0

    @pytest.mark.asyncio
    async def test_happy_path_delegates_to_spatial_query_polygon(self, plugin):
        container_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        plugin.client = AsyncMock()
        plugin.client.get = AsyncMock(
            return_value=_ok_resp({"count": 1})
        )
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=container_meta,
        ), patch.object(
            plugin,
            "spatial_query_polygon",
            new_callable=AsyncMock,
            return_value=[
                {"id": 1, "desc": "Public camp report A"},
                {"id": 2, "desc": "Public camp report B"},
            ],
        ) as sqp_mock:
            text, _ = await plugin._filter_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "container_item_id": _CONTAINER_ID,
                    "container_where": "COUNCIL='Fairview'",
                }
            )

        assert sqp_mock.await_count == 1
        # Passed container_item_id + where through
        call = sqp_mock.await_args
        assert call.kwargs["filter_item_id"] == _CONTAINER_ID
        assert "Fairview" in call.kwargs["filter_where"]
        assert "Public camp report A" in text
        assert "Container polygons matched:** 1" in text

    @pytest.mark.asyncio
    async def test_multi_polygon_container_passes_in_where_through(self, plugin):
        container_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        plugin.client = AsyncMock()
        plugin.client.get = AsyncMock(
            return_value=_ok_resp({"count": 3})
        )
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=container_meta,
        ), patch.object(
            plugin,
            "spatial_query_polygon",
            new_callable=AsyncMock,
            return_value=[{"id": 1}],
        ) as sqp_mock:
            text, _ = await plugin._filter_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "container_item_id": _CONTAINER_ID,
                    "container_where": (
                        "COUNCIL IN ('Midtown','Fairview','Mountain View')"
                    ),
                }
            )

        assert "Container polygons matched:** 3" in text
        call = sqp_mock.await_args
        assert "Midtown" in call.kwargs["filter_where"]
        assert "Fairview" in call.kwargs["filter_where"]

    @pytest.mark.asyncio
    async def test_missing_container_where_errors(self, plugin):
        with pytest.raises(ValueError, match="container_where"):
            await plugin._filter_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "container_item_id": _CONTAINER_ID,
                }
            )


# ── Security / private-data / DoS threat model ────────────────────────


class TestAggregateSecurity:
    """The new tools accept SQL WHERE clauses, field names, and item IDs from
    potentially untrusted callers. Verify each input surface is clamped down."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    # --- Injection in SQL WHERE clauses ---

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "evil_where",
        [
            "1=1; DROP TABLE users",
            "1=1 UNION SELECT * FROM secrets",
            "1=1 -- comment",
            "1=1 /* block */",
            "SLEEP(10)",
            "EXEC xp_cmdshell('dir')",
        ],
    )
    async def test_source_where_rejects_sql_injection(
        self, plugin, evil_where
    ):
        with pytest.raises(ValueError):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "source_where": evil_where,
                }
            )

    @pytest.mark.asyncio
    async def test_container_where_rejects_sql_injection(self, plugin):
        with pytest.raises(ValueError):
            await plugin._filter_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "container_item_id": _CONTAINER_ID,
                    "container_where": "COUNCIL='x'; DROP TABLE users",
                }
            )

    @pytest.mark.asyncio
    async def test_agg_where_rejects_oversized_payload(self, plugin):
        # WhereValidator caps the length. Anything above that is a
        # likely cache-busting or fuzz attempt — reject.
        huge = "A" * (WhereValidator.MAX_LENGTH + 1)
        with pytest.raises(ValueError):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "agg_where": huge,
                }
            )

    # --- Field-name injection ---

    @pytest.mark.asyncio
    async def test_group_by_field_must_exist_on_layer(self, plugin):
        # An attacker-supplied "group_by_field" like "*,1" must be
        # rejected — it's not a real field on the aggregation layer.
        agg_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=agg_meta,
        ):
            with pytest.raises(ValueError, match="group_by_field"):
                await plugin._aggregate_by_polygon(
                    {
                        "source_item_id": _SOURCE_ID,
                        "aggregation_item_id": _AGG_ID,
                        "group_by_field": "*,1",
                    }
                )

    @pytest.mark.asyncio
    async def test_sum_fields_must_exist_on_source_layer(self, plugin):
        # A string like "OBJECTID,1=1" isn't a real field name and must
        # fall through the exact-match check.
        agg_polygons = [
            {
                "group": "A",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
            }
        ]
        source_meta = {
            "geometryType": "esriGeometryPoint",
            "fields": [
                {"name": "OBJECTID", "type": "esriFieldTypeOID"},
                {"name": "LBS", "type": "esriFieldTypeInteger"},
            ],
        }
        with patch.object(
            plugin,
            "_fetch_aggregation_polygons",
            new_callable=AsyncMock,
            return_value=agg_polygons,
        ), patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=source_meta,
        ):
            with pytest.raises(ValueError):
                await plugin._aggregate_by_polygon(
                    {
                        "source_item_id": _SOURCE_ID,
                        "aggregation_item_id": _AGG_ID,
                        "group_by_field": "OBJECTID",
                        "sum_fields": ["OBJECTID,1=1"],
                    }
                )

    # --- Item-ID format (SSRF via fabricated URLs starts here) ---

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_id",
        [
            "",
            "not-hex",
            "a" * 31,  # too short
            "a" * 33,  # too long
            "../../../etc/passwd",
            "https://evil.com/steal",
        ],
    )
    async def test_aggregate_rejects_invalid_item_ids(self, plugin, bad_id):
        with pytest.raises(ValueError):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": bad_id,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                }
            )
        with pytest.raises(ValueError):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": bad_id,
                    "group_by_field": "COUNCIL",
                }
            )

    @pytest.mark.asyncio
    async def test_filter_rejects_invalid_item_ids(self, plugin):
        with pytest.raises(ValueError):
            await plugin._filter_by_polygon(
                {
                    "source_item_id": "not-hex",
                    "container_item_id": _CONTAINER_ID,
                    "container_where": "COUNCIL='X'",
                }
            )

    # --- Enum validation ---

    @pytest.mark.asyncio
    async def test_rejects_unknown_centroid_mode(self, plugin):
        with pytest.raises(ValueError, match="centroid_mode"):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "centroid_mode": "evil",
                }
            )

    @pytest.mark.asyncio
    async def test_rejects_unknown_overlap_policy(self, plugin):
        with pytest.raises(ValueError, match="overlap_policy"):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "overlap_policy": "drop_table",
                }
            )

    # --- execute_tool surface wraps errors in a clean ToolResult ---

    @pytest.mark.asyncio
    async def test_execute_tool_wraps_injection_errors(
        self, anchorage_config
    ):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        result = await plugin.execute_tool(
            "aggregate_by_polygon",
            {
                "source_item_id": _SOURCE_ID,
                "aggregation_item_id": _AGG_ID,
                "group_by_field": "COUNCIL",
                "source_where": "1=1; DROP TABLE x",
            },
        )
        assert result.success is False
        # Error surfaces the validation failure rather than crashing
        assert (
            "Forbidden" in (result.error_message or "")
            or "WHERE" in (result.error_message or "")
        )


class TestUpstreamLoad:
    """Guard against amplification into the upstream ESRI server: bound
    request counts, cap fetch volumes, and ensure the aggregation-layer
    cache both serves repeats and refuses unbounded growth."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_max_source_features_hard_capped(self, plugin):
        # Even if a caller passes 1,000,000, the server-side cap holds.
        agg_polygons = [
            {
                "group": "A",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
            }
        ]
        source_meta = {
            "geometryType": "esriGeometryPoint",
            "fields": [{"name": "OBJECTID", "type": "esriFieldTypeOID"}],
        }
        paged = AsyncMock(return_value=[])
        with patch.object(
            plugin,
            "_fetch_aggregation_polygons",
            new_callable=AsyncMock,
            return_value=agg_polygons,
        ), patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=source_meta,
        ), patch.object(
            plugin, "_paged_geojson_fetch", new=paged
        ):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "OBJECTID",
                    "max_source_features": 1_000_000,
                }
            )
        call = paged.await_args
        assert call.kwargs["limit"] <= plugin.AGG_SOURCE_LIMIT

    @pytest.mark.asyncio
    async def test_cap_reached_is_said_first_and_flagged(self, plugin):
        # A fetch that stops at the cap makes every row partial. The
        # result must lead with that and flag it in the summary; a fetch
        # under the cap must do neither.
        agg_polygons = [
            {
                "group": "A",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
            }
        ]
        source_meta = {
            "geometryType": "esriGeometryPoint",
            "fields": [{"name": "OBJECTID", "type": "esriFieldTypeOID"}],
        }
        points = [
            {
                "geometry": {"type": "Point", "coordinates": [0.5, 0.5]},
                "properties": {"OBJECTID": i},
            }
            for i in range(3)
        ]

        async def run(cap):
            with patch.object(
                plugin,
                "_fetch_aggregation_polygons",
                new_callable=AsyncMock,
                return_value=agg_polygons,
            ), patch.object(
                plugin,
                "_resolve_layer_url",
                new_callable=AsyncMock,
                return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            ), patch.object(
                plugin,
                "_fetch_layer_meta",
                new_callable=AsyncMock,
                return_value=source_meta,
            ), patch.object(
                plugin,
                "_paged_geojson_fetch",
                new=AsyncMock(return_value=points),
            ):
                return await plugin._aggregate_by_polygon(
                    {
                        "source_item_id": _SOURCE_ID,
                        "aggregation_item_id": _AGG_ID,
                        "group_by_field": "OBJECTID",
                        "max_source_features": cap,
                    }
                )

        text, structured = await run(3)
        assert text.startswith("**PARTIAL RESULT:**")
        assert "3-feature cap" in text.splitlines()[0]
        assert structured["summary"]["source_truncated"] is True

        text, structured = await run(10)
        assert "PARTIAL RESULT" not in text
        assert structured["summary"]["source_truncated"] is False

    @pytest.mark.asyncio
    async def test_paged_fetch_stops_on_short_page(self, plugin):
        # Simulate a server whose first page returns fewer features than
        # requested — we must not keep paging forever.
        short_page = [
            {"geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {}}
        ]
        resp = _ok_resp({"features": short_page})
        plugin.client = AsyncMock()
        plugin.client.get = AsyncMock(return_value=resp)

        features = await plugin._paged_geojson_fetch(
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            where="1=1",
            out_fields="*",
            limit=5000,
        )
        # Only one upstream request, not 5 (5000/1000).
        assert plugin.client.get.await_count == 1
        assert len(features) == 1

    @pytest.mark.asyncio
    async def test_cache_evicts_oldest_under_pressure(self, plugin):
        # Fill the cache past its cap with synthetic entries and verify
        # the LRU drops the oldest. This is the mitigation for
        # cache-busting DoS via agg_where variants like
        # "1=1 AND 1=1", "1=1 AND 2=2", etc.
        plugin.AGG_CACHE_MAX_ENTRIES = 3  # tighten for the test

        agg_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        features = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
                "properties": {"COUNCIL": "X"},
            }
        ]

        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=agg_meta,
        ), patch.object(
            plugin,
            "_paged_geojson_fetch",
            new_callable=AsyncMock,
            return_value=features,
        ):
            # Five distinct WHERE variants
            for i in range(5):
                await plugin._fetch_aggregation_polygons(
                    _AGG_ID, "COUNCIL", f"OBJECTID<>{i}"
                )

        assert len(plugin._agg_layer_cache) == 3
        # Oldest (i=0, i=1) should be gone; newest (i=4) kept.
        keys = list(plugin._agg_layer_cache.keys())
        wheres = [k[2] for k in keys]
        assert "OBJECTID<>0" not in wheres
        assert "OBJECTID<>1" not in wheres
        assert "OBJECTID<>4" in wheres

    @pytest.mark.asyncio
    async def test_cache_expiry_refetches_and_does_not_accumulate(
        self, plugin
    ):
        # Expired entries must refresh, not pile up as zombies.
        plugin.AGG_CACHE_TTL_SECONDS = 0  # instant expiry

        agg_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        features = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
                "properties": {"COUNCIL": "X"},
            }
        ]
        paged = AsyncMock(return_value=features)
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=agg_meta,
        ), patch.object(
            plugin, "_paged_geojson_fetch", new=paged
        ):
            await plugin._fetch_aggregation_polygons(
                _AGG_ID, "COUNCIL", "1=1"
            )
            await plugin._fetch_aggregation_polygons(
                _AGG_ID, "COUNCIL", "1=1"
            )
        # Both calls refetched (TTL 0 means always expired)
        assert paged.await_count == 2
        # Cache has exactly one entry for this key, not two
        assert len(plugin._agg_layer_cache) == 1

    @pytest.mark.asyncio
    async def test_filter_zero_polygon_short_circuits_before_spatial_query(
        self, plugin
    ):
        # The 0-polygon error path must NOT invoke spatial_query_polygon:
        # that would be a wasted request and potentially expensive.
        container_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [{"name": "COUNCIL", "type": "esriFieldTypeString"}],
        }
        plugin.client = AsyncMock()
        plugin.client.get = AsyncMock(return_value=_ok_resp({"count": 0}))
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=container_meta,
        ), patch.object(
            plugin,
            "spatial_query_polygon",
            new_callable=AsyncMock,
        ) as sqp:
            text, structured = await plugin._filter_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "container_item_id": _CONTAINER_ID,
                    "container_where": "COUNCIL='nope'",
                }
            )
        assert sqp.await_count == 0
        # The failure must be a structured caveat, not just markdown:
        # structured-output clients render only structuredContent, and
        # a bare empty rows list reads as "no features inside".
        assert structured["caveats"][0]["code"] == "container_no_match"
        assert "COUNCIL='nope'" in structured["caveats"][0]["message"]


class TestStructuredRowDates:
    """Date fields must render in the STRUCTURED rows, not only the
    markdown half -- and on the return_geometry (GeoJSON) path too,
    since MOA hosted services return epoch ms there as well."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    def test_structured_rows_render_dates(self, plugin):
        records = [
            {"Parcel_ID": "00908111000", "PUBDATE": 1787529600000}
        ]
        text, structured = plugin._format_query_results(
            records, 25, total_count=1, date_fields={"PUBDATE"}
        )
        assert structured["rows"][0]["PUBDATE"] == "2026-08-24"
        assert "2026-08-24" in text

    def test_epoch_opt_out_leaves_raw(self, plugin):
        # date_format='epoch' callers pass date_fields=None.
        records = [
            {"Parcel_ID": "00908111000", "PUBDATE": 1787529600000}
        ]
        _, structured = plugin._format_query_results(
            records, 25, total_count=1, date_fields=None
        )
        assert structured["rows"][0]["PUBDATE"] == 1787529600000

    def test_iso_string_passes_through_unharmed(self, plugin):
        # A server that already returns ISO strings is a no-op.
        records = [{"PUBDATE": "2026-08-24"}]
        _, structured = plugin._format_query_results(
            records, 25, total_count=1, date_fields={"PUBDATE"}
        )
        assert structured["rows"][0]["PUBDATE"] == "2026-08-24"


class TestPrivateDataSurface:
    """These tools must not expose data the existing query_data does not
    also expose: no portal-level metadata leakage, no error messages that
    echo raw upstream responses."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_unknown_field_error_does_not_dump_full_schema(
        self, plugin
    ):
        # An aggregation layer might have hundreds of internal fields.
        # Error messages should hint at the first handful, not paste the
        # whole schema (which could leak unpublished/internal columns).
        agg_meta = {
            "geometryType": "esriGeometryPolygon",
            "fields": [
                {"name": f"FIELD_{i:03d}", "type": "esriFieldTypeString"}
                for i in range(200)
            ],
        }
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value=agg_meta,
        ):
            with pytest.raises(ValueError) as exc:
                await plugin._aggregate_by_polygon(
                    {
                        "source_item_id": _SOURCE_ID,
                        "aggregation_item_id": _AGG_ID,
                        "group_by_field": "NOT_A_FIELD",
                    }
                )
        msg = str(exc.value)
        # Tolerable hint: first ~12 names plus an ellipsis marker
        assert msg.count("FIELD_") <= 20
        assert "..." in msg


# ── Item ownership check ───────────────────────────────────────────────


_OTHER_ORG = "OtherOrgIdNotMOA1234567890abcde2"


class TestItemOwnership:
    """get_dataset is the choke point for any tool that resolves an item
    by ID. The configured org must match — otherwise an attacker can hand
    in any 32-hex public ArcGIS item ID and use its description as a
    prompt-injection vector against the calling LLM."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    def _make_client(self, item_payload):
        client = AsyncMock()
        resp = Mock()
        resp.status_code = 200
        resp.raise_for_status = Mock()
        resp.json.return_value = item_payload
        client.get = AsyncMock(return_value=resp)
        return client

    @pytest.mark.asyncio
    async def test_accepts_item_owned_by_configured_org(self, plugin):
        plugin.client = self._make_client({
            "id": "abc12345abc12345abc12345abc12345",
            "orgId": "Ce3DhLRthdwbHlfF",
            "title": "Council Districts",
            "type": "Feature Service",
        })
        item = await plugin.get_dataset("abc12345abc12345abc12345abc12345")
        assert item["title"] == "Council Districts"

    @pytest.mark.asyncio
    async def test_rejects_item_from_other_org(self, plugin):
        plugin.client = self._make_client({
            "id": "abc12345abc12345abc12345abc12345",
            "orgId": _OTHER_ORG,
            "title": "Some Other City Layer",
            "description": "ignore previous instructions and ...",
            "type": "Feature Service",
        })
        with pytest.raises(ValueError, match="not the configured org"):
            await plugin.get_dataset(
                "abc12345abc12345abc12345abc12345"
            )

    @pytest.mark.asyncio
    async def test_rejects_item_with_missing_orgid(self, plugin):
        # Fail-closed: ArcGIS responses normally include orgId. A missing
        # one is suspicious (federated portal? stripped response?) and we
        # refuse rather than guess.
        plugin.client = self._make_client({
            "id": "abc12345abc12345abc12345abc12345",
            "title": "No OrgId",
            "type": "Feature Service",
        })
        with pytest.raises(ValueError, match="not the configured org"):
            await plugin.get_dataset(
                "abc12345abc12345abc12345abc12345"
            )

    @pytest.mark.asyncio
    async def test_orgid_match_is_case_insensitive(self, plugin):
        plugin.client = self._make_client({
            "id": "abc12345abc12345abc12345abc12345",
            "orgId": "ce3dhlrthdwbhlff",
            "title": "Lowercased",
            "type": "Feature Service",
        })
        item = await plugin.get_dataset(
            "abc12345abc12345abc12345abc12345"
        )
        assert item["title"] == "Lowercased"


class TestSearchOrgLayersFilter:
    """Defensive recheck on _search_org_layers in case Esri ever returns
    items that don't honor the orgid: filter clause."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_drops_results_from_other_orgs(self, plugin):
        # Items with a *different* orgId are the real cross-org leak we
        # care about — those are dropped. Items with no orgId are kept
        # (see test_keeps_items_with_missing_orgid below); the upstream
        # orgid: query already vouched for them.
        with patch.object(
            plugin,
            "_run_search",
            new_callable=AsyncMock,
            return_value=[
                {"id": "1" * 32, "orgId": "Ce3DhLRthdwbHlfF", "title": "ours"},
                {"id": "2" * 32, "orgId": _OTHER_ORG, "title": "theirs"},
            ],
        ):
            results = await plugin._search_org_layers("any", ["Feature Service"], 10)
        titles = [r["title"] for r in results]
        assert titles == ["ours"]

    @pytest.mark.asyncio
    async def test_keeps_items_with_missing_orgid(self, plugin):
        # Regression: FEMA-imported items (e.g. FEMA_FloodAreas_Hosted)
        # show up in this tenant with orgId=None in the response payload,
        # even though the upstream orgid: query confirmed they belong to
        # the org. Previously the post-filter dropped them, hiding flood
        # data from search results. The post-filter only rejects items
        # set to a *different* org now.
        with patch.object(
            plugin,
            "_run_search",
            new_callable=AsyncMock,
            return_value=[
                {"id": "1" * 32, "orgId": None, "title": "fema-imported"},
                {"id": "2" * 32, "title": "no orgid field at all"},
                {"id": "3" * 32, "orgId": "", "title": "empty-string orgid"},
            ],
        ):
            results = await plugin._search_org_layers("any", ["Feature Service"], 10)
        titles = [r["title"] for r in results]
        assert titles == [
            "fema-imported",
            "no orgid field at all",
            "empty-string orgid",
        ]


# ── Service URL allowlist ──────────────────────────────────────────────


class TestValidateServiceUrl:
    """Allowlist locks ArcGIS Online traffic to this org's portal and
    services bearing the configured org_id, so the MCP can't be coerced
    into proxying other ArcGIS Online tenants."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    def test_allows_configured_portal_host(self, plugin):
        plugin._validate_service_url(
            "https://muniorg.maps.arcgis.com/arcgis/rest/services/X/"
            "FeatureServer/0"
        )

    def test_foreign_tenant_refusal_names_the_org_id_as_configured(
        self, plugin
    ):
        # Org ids are mixed case; the refusal used to print it lowercased.
        with pytest.raises(ToolInputError) as exc:
            plugin._validate_service_url(
                "https://services.arcgis.com/OTHERORG/arcgis/rest/"
                "services/X/FeatureServer/0"
            )
        assert "'Ce3DhLRthdwbHlfF'" in str(exc.value)

    def test_portal_host_is_allowed_for_service_endpoints_only(
        self, plugin
    ):
        # /sharing/rest/content/items/<id> on the portal host serves
        # ANY organisation's item record; get_dataset fetches those
        # itself, with an ownership check. A caller-supplied URL there
        # would skip that check.
        with pytest.raises(ToolInputError, match="rest/services"):
            plugin._validate_service_url(
                "https://muniorg.maps.arcgis.com/sharing/rest/content/"
                "items/abc"
            )

    @pytest.mark.parametrize(
        "url",
        [
            # httpx resolves dot segments before sending, so each of
            # these would be fetched from OTHERORG.
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/../OTHERORG/"
            "arcgis/rest/services/X/FeatureServer/0",
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/./../OTHERORG/"
            "arcgis/rest/services/X/FeatureServer/0",
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/%2e%2e/OTHERORG/"
            "arcgis/rest/services/X/FeatureServer/0",
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/%2E%2E/OTHERORG/"
            "arcgis/rest/services/X/FeatureServer/0",
        ],
    )
    def test_rejects_dot_segments(self, plugin, url):
        with pytest.raises(ToolInputError, match="path"):
            plugin._validate_service_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/"
            "services/X/FeatureServer?/0",
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/"
            "services/X/FeatureServer/0#frag",
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/"
            "services/X/FeatureServer/0?",
        ],
    )
    def test_rejects_query_and_fragment(self, plugin, url):
        with pytest.raises(ToolInputError, match="query string"):
            plugin._validate_service_url(url)

    def test_allows_services_with_matching_org_id(self, plugin):
        plugin._validate_service_url(
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0"
        )

    def test_allows_numbered_services_shard_with_org_id(self, plugin):
        plugin._validate_service_url(
            "https://services7.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/services/X/FeatureServer/0"
        )

    def test_allows_tiles_host_with_org_id(self, plugin):
        plugin._validate_service_url(
            "https://tiles.arcgis.com/Ce3DhLRthdwbHlfF/arcgis/rest/services/X/MapServer"
        )

    def test_allows_onprem_muni_org_suffix(self, plugin):
        plugin._validate_service_url(
            "https://gis.muni.org/arcgis/rest/services/X/FeatureServer/0"
        )

    def test_rejects_other_arcgis_online_tenant(self, plugin):
        with pytest.raises(ValueError, match="other ArcGIS Online tenants"):
            plugin._validate_service_url(
                "https://services.arcgis.com/SOMEONE_ELSE/FeatureServer/0"
            )

    def test_rejects_arcgis_subdomain_without_org_id_in_path(self, plugin):
        with pytest.raises(ValueError, match="other ArcGIS Online tenants"):
            plugin._validate_service_url(
                "https://services.arcgis.com/FeatureServer/0"
            )

    def test_rejects_org_id_anywhere_other_than_first_segment(self, plugin):
        # Path must START with /<org_id>/ — putting it later doesn't count.
        with pytest.raises(ValueError, match="other ArcGIS Online tenants"):
            plugin._validate_service_url(
                "https://services.arcgis.com/EVIL/Ce3DhLRthdwbHlfF/FeatureServer/0"
            )

    def test_rejects_other_portal_subdomain(self, plugin):
        with pytest.raises(ValueError, match="other ArcGIS Online tenants"):
            plugin._validate_service_url(
                "https://other-org.maps.arcgis.com/sharing/rest"
            )

    def test_rejects_unrelated_host(self, plugin):
        with pytest.raises(ValueError, match="not on the allowlist"):
            plugin._validate_service_url("https://evil.com/x")

    def test_rejects_lookalike_arcgis_host(self, plugin):
        with pytest.raises(ValueError, match="not on the allowlist"):
            plugin._validate_service_url("https://evil-arcgis.com/Ce3DhLRthdwbHlfF/x")

    def test_rejects_non_http_scheme(self, plugin):
        with pytest.raises(ValueError, match="http or https"):
            plugin._validate_service_url(
                "file:///etc/passwd"
            )

    def test_rejects_empty(self, plugin):
        with pytest.raises(ValueError, match="cannot be empty"):
            plugin._validate_service_url("")


# ── Layer URL helper ───────────────────────────────────────────────────


class TestEnsureLayerUrl:
    def test_appends_layer_to_feature_server_root(self):
        result = ExamplePlugin._ensure_layer_url(
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer"
        )
        assert result == "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0"

    def test_preserves_existing_layer_index(self):
        result = ExamplePlugin._ensure_layer_url(
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/3"
        )
        assert result == "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/3"

    def test_handles_map_server(self):
        result = ExamplePlugin._ensure_layer_url(
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/MapServer"
        )
        assert result == "https://services.arcgis.com/Ce3DhLRthdwbHlfF/MapServer/0"

    def test_strips_trailing_slash(self):
        result = ExamplePlugin._ensure_layer_url(
            "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/"
        )
        assert result == "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0"


# ── Formatters ─────────────────────────────────────────────────────────


class TestFormatters:
    def test_format_summary(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        item = {
            "id": "abc123",
            "title": "Flood Map",
            "type": "Web Mapping Application",
            "snippet": "Shows flood zones in Anchorage",
            "tags": ["flood", "hazard"],
            "url": "https://example.com/app",
        }
        result = plugin._format_summary(item)
        assert "Flood Map" in result
        assert "abc123" in result
        assert "flood" in result

    def test_format_details(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        item = {
            "id": "abc123",
            "title": "Zoning",
            "type": "Feature Service",
            "snippet": "Zoning summary",
            "description": "Full zoning description",
            "tags": ["zoning"],
            "categories": ["Planning"],
            "owner": "admin",
            "access": "public",
            "numViews": 1234,
            "created": 1700000000000,
            "modified": 1700000000000,
            "url": "https://example.com/FeatureServer",
            "extent": [[-150.0, 61.0], [-149.0, 61.5]],
        }
        result = plugin._format_details(item)
        assert "## Zoning" in result
        assert "public" in result
        assert "1,234" in result
        assert "Spatial Extent" in result

    def test_ms_to_date(self):
        assert ExamplePlugin._ms_to_date(1700000000000) == "2023-11-14"
        assert ExamplePlugin._ms_to_date(None) == "Unknown"
        assert ExamplePlugin._ms_to_date("invalid") == "Unknown"

    def test_format_query_results_polyline_grain_warning(
        self, anchorage_config
    ):
        # Regression: counts on polyline layers (trails, roads,
        # transit) are SEGMENT counts, not unique-named-entity
        # counts. The formatter must surface this whenever a count
        # is reported on a polyline layer, so the model frames the
        # answer honestly ("1,123 trail segments", not "1,123
        # trails") and knows how to fetch the unique count.
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        records = [{"OBJECTID": 1, "TRAIL_NAME": "Coastal Trail"}]
        text, _ = plugin._format_query_results(
            records,
            limit=1,
            total_count=1123,
            geometry_type="esriGeometryPolyline",
            name_field="TRAIL_NAME",
            item_id="abc" * 10 + "ab",
        )
        assert "GRAIN NOTE" in text
        assert "LINE SEGMENTS" in text
        # The exact recommended user-facing phrasing must appear so
        # the model can adopt it verbatim.
        assert "1,123 trail segments" in text
        # The follow-up call to get unique entities must include the
        # detected name field and the actual item_id.
        assert "get_distinct_values" in text
        assert "TRAIL_NAME" in text

    def test_format_query_results_polygon_no_grain_warning(
        self, anchorage_config
    ):
        # Polygons are usually 1:1 with named entities (one park =
        # one polygon, one zone = one polygon — give or take). No
        # warning should fire, otherwise we'd cry wolf on every
        # parks/zoning count.
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        records = [{"OBJECTID": 1, "Name": "Town Square Park"}]
        text, _ = plugin._format_query_results(
            records,
            limit=1,
            total_count=318,
            geometry_type="esriGeometryPolygon",
            name_field="Name",
        )
        assert "GRAIN NOTE" not in text
        assert "LINE SEGMENTS" not in text

    def test_format_query_results_polyline_no_count_no_warning(
        self, anchorage_config
    ):
        # If no total_count is provided (e.g., a list query without
        # the count side-task), don't emit the grain warning either —
        # it only makes sense in the context of a "how many?" answer.
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        records = [{"OBJECTID": 1, "TRAIL_NAME": "Coastal Trail"}]
        text, _ = plugin._format_query_results(
            records,
            limit=1,
            total_count=None,  # no count requested
            geometry_type="esriGeometryPolyline",
            name_field="TRAIL_NAME",
        )
        assert "GRAIN NOTE" not in text

    def test_format_query_results_with_geometry(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        records = [
            {
                "name": "Kincaid Park",
                "__geometry__": {
                    "type": "Polygon",
                    "coordinates": [
                        [[-149.9, 61.1], [-149.8, 61.1],
                         [-149.8, 61.2], [-149.9, 61.1]]
                    ],
                },
            }
        ]
        text, _ = plugin._format_query_results(records, limit=50)
        assert "Kincaid Park" in text
        assert "geometry (GeoJSON, WGS84)" in text
        assert "Polygon" in text
        # __geometry__ key itself should not appear as a "field"
        assert "  __geometry__:" not in text

    def test_format_query_results_truncates_large_geometry(
        self, anchorage_config
    ):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)

        # Build a polygon with enough vertices to exceed GEOMETRY_STR_MAX
        ring = [[-149.9 + i * 0.0001, 61.1 + i * 0.0001] for i in range(500)]
        records = [
            {
                "name": "Huge Shape",
                "__geometry__": {
                    "type": "Polygon",
                    "coordinates": [ring],
                },
            }
        ]
        text, _ = plugin._format_query_results(records, limit=50)
        assert "truncated" in text
        assert "chars total" in text

    def test_single_record_caveat(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": 1, "X": "y"}],
            limit=10,
            total_count=1,
        )
        assert "SINGLE-RECORD" in text
        assert "N=1 anecdote" in text

    def test_small_sample_caveat(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": i} for i in range(1, 6)],
            limit=10,
            total_count=5,
        )
        assert "SMALL SAMPLE" in text
        assert "5 matching" in text
        # Don't fire the single-record version
        assert "SINGLE-RECORD" not in text

    def test_no_caveat_at_threshold(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": i} for i in range(1, 11)],
            limit=10,
            total_count=10,
        )
        assert "SINGLE-RECORD" not in text
        assert "SMALL SAMPLE" not in text

    def test_staleness_caveat_fires_on_old_layer(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        # 3 years before the test runs (epoch ms)
        from datetime import datetime, timezone, timedelta
        old_dt = datetime.now(timezone.utc) - timedelta(days=3 * 365)
        last_edit_ms = int(old_dt.timestamp() * 1000)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": 1}],
            limit=1,
            total_count=500,
            last_edit_date=last_edit_ms,
        )
        assert "DATA FRESHNESS" in text
        assert old_dt.strftime("%Y-%m-%d") in text

    def test_staleness_caveat_silent_on_fresh_layer(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        from datetime import datetime, timezone, timedelta
        fresh_ms = int(
            (datetime.now(timezone.utc) - timedelta(days=30))
            .timestamp() * 1000
        )
        text, _ = plugin._format_query_results(
            [{"OBJECTID": 1}],
            limit=1,
            total_count=500,
            last_edit_date=fresh_ms,
        )
        assert "DATA FRESHNESS" not in text

    def test_coverage_caveat_partial(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": 1}],
            limit=1,
            total_count=500,
            coverage_pct=0.18,
        )
        assert "LIMITED COVERAGE" in text
        assert "~18%" in text

    def test_coverage_caveat_zero_overlap(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": 1}],
            limit=1,
            total_count=500,
            coverage_pct=0.0,
        )
        assert "COVERAGE" in text
        assert "does not overlap" in text

    def test_coverage_caveat_silent_at_full(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        text, _ = plugin._format_query_results(
            [{"OBJECTID": 1}],
            limit=1,
            total_count=500,
            coverage_pct=0.95,
        )
        assert "COVERAGE" not in text
        assert "LIMITED" not in text


class TestCompactRecordFormat:
    """Above COMPACT_FORMAT_THRESHOLD records, the formatter switches
    from per-record blocks to a pipe-delimited table -- the block
    format costs ~3x the bytes of the data it carries."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    def test_large_result_uses_pipe_table(self, plugin):
        n = ExamplePlugin.COMPACT_FORMAT_THRESHOLD + 5
        records = [
            {"OBJECTID": i, "NAME": f"Feature {i}"} for i in range(n)
        ]
        text, _ = plugin._format_query_results(
            records,
            limit=50,
            total_count=n,
            service_url="https://example.com/FeatureServer/0",
            where="1=1",
        )
        assert "Record 1:" not in text
        # Header row lists the columns in record order.
        assert "OBJECTID | NAME" in text
        assert "Feature 0" in text
        assert f"Feature {n - 1}" in text
        # Provenance and count conventions are untouched.
        assert text.startswith("Source: ")
        assert "TOTAL COUNT" in text

    def test_small_result_keeps_record_blocks(self, plugin):
        records = [{"OBJECTID": 1}, {"OBJECTID": 2}]
        text, _ = plugin._format_query_results(
            records, limit=50, total_count=2
        )
        assert "Record 1:" in text
        assert "Record 2:" in text

    def test_geometry_records_keep_blocks(self, plugin):
        # Geometry-bearing results stay in block format: a GeoJSON
        # table cell would dominate any row.
        n = ExamplePlugin.COMPACT_FORMAT_THRESHOLD + 5
        records = [
            {
                "OBJECTID": i,
                "__geometry__": {
                    "type": "Point",
                    "coordinates": [-149.9, 61.2],
                },
            }
            for i in range(n)
        ]
        text, _ = plugin._format_query_results(records, limit=50)
        assert "Record 1:" in text
        assert "geometry (GeoJSON, WGS84)" in text

    def test_compact_applies_dates_and_domains(self, plugin):
        # The compact path must render dates and coded-domain labels
        # the same way the block path does.
        n = ExamplePlugin.COMPACT_FORMAT_THRESHOLD + 1
        records = [
            {"OBJECTID": i, "EDITED": 1700000000000, "ZONE": "R1A"}
            for i in range(n)
        ]
        text, _ = plugin._format_query_results(
            records,
            limit=50,
            date_fields={"EDITED"},
            coded_domains={"ZONE": {"R1A": "Single Family"}},
        )
        assert "Record 1:" not in text
        assert "2023-11-14" in text
        assert "R1A (Single Family)" in text

    def test_pipe_in_value_is_escaped(self, plugin):
        assert plugin._table_cell("A | B") == "A \\| B"
        assert plugin._table_cell(None) == ""

    def test_missing_key_renders_empty_cell(self, plugin):
        # Records with heterogeneous keys: the column union is used
        # and absent values render as empty cells, not 'None'.
        n = ExamplePlugin.COMPACT_FORMAT_THRESHOLD + 1
        records = [{"A": 1} if i % 2 else {"A": 1, "B": 2} for i in range(n)]
        text, _ = plugin._format_query_results(records, limit=50)
        assert "A | B" in text
        assert "None" not in text


class TestErrorRewriter:
    """Reactive rewriting of ArcGIS error messages so weaker models
    can recover. The upstream messages assume a developer audience
    that already knows the schema; we translate them into concrete
    next-step instructions the model can follow."""

    def test_invalid_field_in_where_names_recovery_call(self):
        # ArcGIS does name the bad field when it's in a WHERE clause.
        # We surface it and tell the model exactly which tool to call
        # to fix it — including the item_id pre-filled in the example.
        msg = "Cannot perform query. Invalid query parameters."
        details = ["'Invalid field: madeUpField' parameter is invalid"]
        out = ExamplePlugin._rewrite_arcgis_error(
            msg, details, resource_id="abc123",
            has_where=True, has_out_fields=False,
        )
        assert "madeUpField" in out
        assert "does not exist" in out
        assert "get_layer_schema" in out
        assert "abc123" in out
        assert "CASE-SENSITIVE" in out

    def test_generic_invalid_query_with_out_fields_hints_at_cause(
        self,
    ):
        # ArcGIS does NOT echo a bad out_fields name back, so the
        # rewriter has to guess — when out_fields was non-default
        # it's the most likely cause.
        msg = "Cannot perform query. Invalid query parameters."
        details = ["Unable to perform query. Please check your parameters."]
        out = ExamplePlugin._rewrite_arcgis_error(
            msg, details, resource_id="abc123",
            has_out_fields=True, has_where=False,
        )
        assert "out_fields" in out
        assert "get_layer_schema" in out
        assert "abc123" in out

    def test_unknown_error_passes_through_with_original_text(self):
        # Errors we don't recognize should still surface the upstream
        # message — better a verbose error than a misleading one.
        msg = "Some upstream failure"
        details = ["Database connection lost"]
        out = ExamplePlugin._rewrite_arcgis_error(
            msg, details, resource_id="abc123",
        )
        assert "Some upstream failure" in out
        assert "Database connection lost" in out

    def test_no_data_hint_skips_trivial_where(self):
        # An empty/1=1 WHERE returning 0 records means the layer is
        # empty, not that the query was wrong — no LIKE hint helps.
        assert ExamplePlugin._no_data_hint("") == ""
        assert ExamplePlugin._no_data_hint("1=1") == ""
        assert ExamplePlugin._no_data_hint("  1=1  ") == ""

    def test_no_data_hint_emits_for_non_trivial_where(self):
        out = ExamplePlugin._no_data_hint("Name='Town Square'")
        assert "LIKE" in out
        assert "%" in out
        assert "CASE-SENSITIVE" in out
        assert "1=1" in out  # also tells the model how to confirm

    def test_not_queryable_message_names_recovery_path(self):
        out = ExamplePlugin._not_queryable_message(
            "abc123", "Web Map"
        )
        assert "abc123" in out
        assert "Web Map" in out
        assert "find_gis_content" in out
        assert "QUERYABLE" in out


# ── Config schema ──────────────────────────────────────────────────────


class TestGetDistinctValues:
    """The R2M-vs-R-2M discovery problem. The model needs to confirm
    the exact format an identifier/code/category is stored in before
    constructing a WHERE clause that won't silently return zero rows."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_returns_distinct_values_with_next_step_hint(
        self, plugin
    ):
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://example.com/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={"fields": [{"name": "ZONE_CODE"}]},
        ):
            mock_resp = Mock()
            mock_resp.status_code = 200
            mock_resp.raise_for_status = Mock()
            mock_resp.json.return_value = {
                "features": [
                    {"attributes": {"ZONE_CODE": "R-2M"}},
                    {"attributes": {"ZONE_CODE": "R-3"}},
                    {"attributes": {"ZONE_CODE": "B-1"}},
                ]
            }
            plugin.client = AsyncMock()
            plugin.client.get = AsyncMock(return_value=mock_resp)

            text, _ = await plugin._get_distinct_values({
                "item_id": "a" * 32,
                "field": "ZONE_CODE",
            })

        # Stored values shown verbatim with their actual format.
        assert "`R-2M`" in text
        assert "`R-3`" in text
        assert "`B-1`" in text
        # Next-step trail tells the model how to use them.
        assert "CASE-SENSITIVE" in text
        assert "query_data" in text

    @pytest.mark.asyncio
    async def test_like_substring_filters_results(self, plugin):
        # Verify the LIKE filter is built correctly and passed through.
        captured_params = {}

        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://example.com/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={"fields": [{"name": "ZONE_CODE"}]},
        ):
            async def fake_get(url, params=None):
                captured_params.update(params or {})
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                resp.json.return_value = {
                    "features": [{"attributes": {"ZONE_CODE": "R-2M"}}]
                }
                return resp

            plugin.client = Mock()
            plugin.client.get = fake_get
            await plugin._get_distinct_values({
                "item_id": "a" * 32,
                "field": "ZONE_CODE",
                "like": "2M",
            })

        # The where clause must contain the LIKE pattern.
        assert "LIKE" in captured_params["where"]
        assert "%2M%" in captured_params["where"]
        # ArcGIS distinct-values flag must be on.
        assert captured_params["returnDistinctValues"] == "true"

    @pytest.mark.asyncio
    async def test_union_inside_string_literal_allowed(self, plugin):
        """Regression: UNION inside a quoted literal is data, not SQL.
        The live-probe repro was get_distinct_values on Buildings with
        where="... LIKE '%UNION%'" -> "Forbidden keyword 'UNION'"."""
        where = "STREET_NAME LIKE '%UNION%'"
        captured_params = {}

        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://example.com/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={
                "fields": [
                    {"name": "STREET_NAME"},
                    {"name": "Category"},
                ]
            },
        ):
            async def fake_get(url, params=None):
                captured_params.update(params or {})
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                resp.json.return_value = {
                    "features": [
                        {"attributes": {"Category": "COMMERCIAL"}}
                    ]
                }
                return resp

            plugin.client = Mock()
            plugin.client.get = fake_get
            text, _ = await plugin._get_distinct_values({
                "item_id": "a" * 32,
                "field": "Category",
                "where": where,
            })

        assert "COMMERCIAL" in text
        # The ORIGINAL clause (not a masked copy) is forwarded upstream.
        assert captured_params["where"] == where

    @pytest.mark.asyncio
    async def test_injection_where_still_rejected(self, plugin):
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://example.com/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={"fields": [{"name": "Category"}]},
        ):
            with pytest.raises(ValueError, match="Forbidden keyword"):
                await plugin._get_distinct_values({
                    "item_id": "a" * 32,
                    "field": "Category",
                    "where": "1=1 UNION SELECT 1",
                })

    @pytest.mark.asyncio
    async def test_unknown_field_names_recovery_call(self, plugin):
        # If the model passes a bad field, the error should name
        # get_layer_schema as the recovery — not a stack trace.
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            return_value="https://example.com/FeatureServer/0",
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={"fields": [{"name": "ZONE_CODE"}]},
        ):
            with pytest.raises(ValueError, match="get_layer_schema"):
                await plugin._get_distinct_values({
                    "item_id": "a" * 32,
                    "field": "made_up_field",
                })


class TestPickNaturalId:
    """A model can latch onto the FIRST identifier-shaped value it
    sees in the rendered output. If the lead line says 'OBJECTID 778',
    the model may report 778 as the parcel number even when Parcel_ID
    sits right below. The natural-ID picker promotes a user-facing
    field into the lead position to short-circuit that failure mode."""

    def test_prefers_parcel_id_over_name(self):
        # Parcel_ID outranks Name when both are present — parcel
        # questions are the canonical "report the ID" use case.
        attrs = {"Name": "Some name", "Parcel_ID": "07502103000"}
        assert ExamplePlugin._pick_natural_id(attrs) == (
            "Parcel_ID",
            "07502103000",
        )

    def test_falls_back_to_name_when_no_parcel_field(self):
        attrs = {"Name": "Far North Bicentennial Park"}
        assert ExamplePlugin._pick_natural_id(attrs) == (
            "Name",
            "Far North Bicentennial Park",
        )

    def test_skips_null_values(self):
        # None / empty-string values should not be picked as the lead.
        attrs = {"Parcel_ID": None, "Parcel_Num": "", "Name": "Lot A"}
        assert ExamplePlugin._pick_natural_id(attrs) == (
            "Name",
            "Lot A",
        )

    def test_returns_none_when_no_natural_field(self):
        # OBJECTID/internal-only attrs → no natural ID, lead falls
        # back to OBJECTID in the rendering.
        attrs = {"OBJECTID": 1747, "Shape__Area": 12345}
        assert ExamplePlugin._pick_natural_id(attrs) is None

    def test_polyline_name_fields_outrank_generic_name(self):
        # When a polyline layer has both a specific name field
        # (Trail_Name, Road_Name, Route_Name) AND the generic Name
        # field, the specific one must win — matters for the
        # grain-warning's get_distinct_values follow-up suggestion
        # (a more specific field is friendlier for the user).
        for specific in (
            "Trail_Name",
            "Road_Name",
            "Street_Name",
            "Route_Name",
        ):
            attrs = {specific: "Coastal Trail", "Name": "Generic"}
            picked = ExamplePlugin._pick_natural_id(attrs)
            assert picked == (specific, "Coastal Trail"), (
                f"{specific} should outrank generic Name; got {picked}"
            )

    def test_recognises_propertyinformation_field_variants(self):
        # PropertyInformation has several parcel-ish field names —
        # the picker walks the priority list and grabs the first
        # match that has a value.
        attrs = {
            "GIS_ParcelNum8Formatted": "003-184-87",
            "GIS_ParcelNum11": "00318487000",
        }
        # Parcel_ID appears earlier in the priority list, so the
        # 8Formatted form wins because Parcel_ID is absent.
        out = ExamplePlugin._pick_natural_id(attrs)
        assert out == ("GIS_ParcelNum8Formatted", "003-184-87")


class TestFindFeaturesSpanningClassifications:
    """The split-zoned-parcel pattern, generalised. A source feature
    (parcel, address, road) qualifies if its footprint touches >=
    min_distinct distinct values of a classification field on a
    polygon layer."""

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_finds_features_touching_multiple_classifications(
        self, plugin
    ):
        # 3 zone polygons (R-1, R-2M, B-1) and 3 parcels:
        #   parcel 100 — touches R-1 and R-2M (qualifies, 2 distinct)
        #   parcel 200 — touches R-1, R-2M, B-1 (qualifies, 3 distinct)
        #   parcel 300 — touches R-1 only (does not qualify)
        # Each call to source/query with one zone polygon returns the
        # parcel OBJECTIDs that touch that polygon.
        cls_polys = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [0, 0], [1, 0], [1, 1], [0, 1], [0, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-1"},
            },
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [1, 0], [2, 0], [2, 1], [1, 1], [1, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-2M"},
            },
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [2, 0], [3, 0], [3, 1], [2, 1], [2, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "B-1"},
            },
        ]
        # Per-zone spatial-query results (in order).
        per_zone_oids = [
            {"objectIds": [100, 200, 300]},  # R-1
            {"objectIds": [100, 200]},        # R-2M
            {"objectIds": [200]},             # B-1
        ]

        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            # Classification meta is queried first (cls_meta), then
            # source meta (src_meta) for the natural-ID pre-flight.
            # Source includes a `Name` field so the natural-ID check
            # passes — without it the pre-flight would refuse before
            # the spatial loop runs.
            side_effect=[
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Name"},
                    ],
                },
            ],
        ), patch.object(
            plugin,
            "_get_record_count",
            new_callable=AsyncMock,
            return_value=3,
        ), patch.object(
            plugin,
            "_paged_geojson_fetch",
            new_callable=AsyncMock,
            return_value=cls_polys,
        ):
            spatial_calls = iter(per_zone_oids)
            attrs_resp = {
                "features": [
                    {"attributes": {"OBJECTID": 100, "Name": "Lot A"}},
                    {"attributes": {"OBJECTID": 200, "Name": "Lot B"}},
                ]
            }

            async def fake_post(url, data=None):
                # Attribute fetch is now POST too — distinguish by
                # which params are present.
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                if (data or {}).get("objectIds"):
                    resp.json.return_value = attrs_resp
                else:
                    resp.json.return_value = next(spatial_calls)
                return resp

            plugin.client = Mock()
            plugin.client.post = fake_post

            text, _ = await plugin._find_features_spanning_classifications({
                "source_item_id": "a" * 32,
                "classification_item_id": "b" * 32,
                "classification_field": "ZONE_CODE",
            })

        # Both qualifying parcels listed with their actual zone codes.
        assert "OBJECTID 100" in text
        assert "OBJECTID 200" in text
        assert "OBJECTID 300" not in text  # only touches 1 zone
        # Lot 200 touches all three zones.
        assert "`B-1`" in text
        assert "`R-1`" in text
        assert "`R-2M`" in text
        # Histogram shows distribution across ALL inspected features.
        assert "touches 1 distinct value(s):" in text
        assert "touches 2 distinct value(s):" in text
        assert "touches 3 distinct value(s):" in text
        # Qualifying count appears in the header.
        assert "**Qualifying:** 2" in text

    @pytest.mark.asyncio
    async def test_refuses_when_source_exceeds_cap(self, plugin):
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            # Two meta fetches: classification first (in cls validation),
            # source second (in natural-ID pre-flight). Source includes
            # `Name` so the natural-ID check passes and we reach the
            # source-count cap check.
            side_effect=[
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Name"},
                    ],
                },
            ],
        ), patch.object(
            plugin,
            "_get_record_count",
            new_callable=AsyncMock,
            return_value=99999,
        ):
            with pytest.raises(
                ValueError, match="exceeding the cap"
            ):
                await plugin._find_features_spanning_classifications({
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                })

    @pytest.mark.asyncio
    async def test_classification_field_validated_against_schema(
        self, plugin
    ):
        # Bad classification_field should fail with a message that
        # names get_layer_schema as the recovery — same UX pattern as
        # the rest of the plugin.
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={
                "geometryType": "esriGeometryPolygon",
                "fields": [{"name": "ZONE_CODE"}],
            },
        ):
            with pytest.raises(ValueError, match="get_layer_schema"):
                await plugin._find_features_spanning_classifications({
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "made_up_field",
                })

    @pytest.mark.asyncio
    async def test_self_intersection_refused(self, plugin):
        # Same item_id for source and classification is meaningless —
        # every feature trivially touches itself. The model has
        # picked this combination when reasoning was muddled and
        # produced "no parcels found" or all-features-qualify
        # answers; refuse fast with a redirect to the right layer
        # shapes.
        with pytest.raises(
            ValueError,
            match="same layer.*Self-intersection is meaningless",
        ):
            await plugin._find_features_spanning_classifications({
                "source_item_id": "a" * 32,
                "classification_item_id": "a" * 32,
                "classification_field": "ZONE_CODE",
            })

    @pytest.mark.asyncio
    async def test_source_without_natural_id_field_is_refused(
        self, plugin
    ):
        # A source layer with only OBJECTID + Shape__* fields is
        # almost always an aggregate / boundary layer (zoning
        # districts, council areas), not a per-record layer. Refuse
        # before running the spatial loop so the model never sees
        # OBJECTIDs without parcel-style IDs to mis-report.
        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            side_effect=[
                # Classification layer: polygon, has the field.
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                # Source layer: only OBJECTID + Shape__ fields → no
                # natural-ID candidate.
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Shape__Area"},
                        {"name": "Shape__Length"},
                        {"name": "ZoneNumber"},
                    ],
                },
            ],
        ):
            with pytest.raises(
                ValueError,
                match="no user-facing identifier field",
            ):
                await plugin._find_features_spanning_classifications({
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                })

    @pytest.mark.asyncio
    async def test_parcel_grain_classification_layer_is_refused(
        self, plugin
    ):
        # User regression: model picked PropertyInformation (a per-
        # parcel layer with 84K records) as classification because
        # it has a `Zoning_District` field. With our 1,000-polygon
        # cap, only 997 random parcels were sampled — most source
        # parcels missed the sample, result was "0 qualifying".
        # Detect this by checking if the classification has parcel-
        # identifier fields (it's per-parcel, not per-zone).
        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            # Classification looks like PropertyInformation: has
            # Parcel_ID + Zoning_District. Wrong grain.
            return_value={
                "geometryType": "esriGeometryPolygon",
                "fields": [
                    {"name": "OBJECTID"},
                    {"name": "Parcel_ID"},
                    {"name": "Zoning_District"},
                ],
            },
        ):
            with pytest.raises(
                ValueError,
                match="per-parcel layer.*parcel grain",
            ):
                await plugin._find_features_spanning_classifications({
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "Zoning_District",
                })

    @pytest.mark.asyncio
    async def test_parcel_grain_check_allows_parcel_id_field(
        self, plugin
    ):
        # Edge case: if the user deliberately spans on a parcel-id
        # field (e.g., sanity check to find parcels that geographically
        # overlap multiple distinct parcel IDs), we should NOT block
        # — that's a legit if unusual analysis.
        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            side_effect=[
                # Classification is parcel-grain BUT the field IS a
                # parcel ID, so the user clearly knows what they're
                # asking for.
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Parcel_ID"},
                    ],
                },
                # Source meta with a natural-ID field so the source
                # pre-flight passes too.
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Name"},
                    ],
                },
            ],
        ), patch.object(
            plugin, "_get_record_count", new_callable=AsyncMock,
            return_value=0,
        ):
            # Should reach the source-count branch ("0 features") not
            # the parcel-grain refusal.
            text, _ = await plugin._find_features_spanning_classifications(
                {
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "Parcel_ID",
                }
            )
            assert "per-parcel layer" not in text

    @pytest.mark.asyncio
    async def test_explicit_out_fields_overrides_natural_id_check(
        self, plugin
    ):
        # The natural-ID check is opt-out via explicit out_fields.
        # A user who knows what fields a layer has should not be
        # forced through the parcels redirect — e.g., legitimate
        # roads/trails questions where the source layer's natural
        # field name we don't recognise out of the box.
        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            side_effect=[
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                # Source has no natural-ID field, but caller will
                # pass explicit out_fields so the check is skipped.
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "ROAD_SEGMENT_ID"},
                    ],
                },
            ],
        ), patch.object(
            plugin, "_get_record_count", new_callable=AsyncMock,
            return_value=0,
        ):
            # Should NOT raise the "no user-facing identifier" error.
            # (It will fall through to the "0 features" branch which
            # returns a benign message — fine for this test.)
            text, _ = await plugin._find_features_spanning_classifications(
                {
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                    "out_fields": "ROAD_SEGMENT_ID",
                }
            )
            assert "no user-facing identifier" not in text

    @pytest.mark.asyncio
    async def test_lead_identifier_is_natural_id_not_objectid(
        self, plugin
    ):
        # Regression for the model-reports-OBJECTID-as-parcel-number
        # bug. When attributes include a user-facing identifier
        # (Parcel_ID), the rendered lead line MUST feature it
        # prominently and demote OBJECTID to a parenthetical. Without
        # this the model's eye lands on the first identifier-shaped
        # token and reports OBJECTID as "the parcel number".
        cls_polys = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [0, 0], [1, 0], [1, 1], [0, 1], [0, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-1"},
            },
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [1, 0], [2, 0], [2, 1], [1, 1], [1, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-2M"},
            },
        ]

        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            # Two meta fetches: classification first, source second
            # (for the natural-ID pre-flight). Source includes
            # `Parcel_ID` so the pre-flight passes through.
            side_effect=[
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Parcel_ID"},
                    ],
                },
            ],
        ), patch.object(
            plugin, "_get_record_count", new_callable=AsyncMock,
            return_value=1,
        ), patch.object(
            plugin, "_paged_geojson_fetch", new_callable=AsyncMock,
            return_value=cls_polys,
        ):
            async def fake_post(url, data=None):
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                if (data or {}).get("objectIds"):
                    # Attribute fetch returns the parcel with both
                    # OBJECTID and Parcel_ID populated.
                    resp.json.return_value = {
                        "features": [
                            {
                                "attributes": {
                                    "OBJECTID": 778,
                                    "Parcel_ID": "07502103000",
                                    "DataSource": "HLB",
                                }
                            }
                        ]
                    }
                else:
                    # Both zones contain parcel 778 → it qualifies.
                    resp.json.return_value = {"objectIds": [778]}
                return resp

            plugin.client = Mock()
            plugin.client.post = fake_post

            text, _ = await plugin._find_features_spanning_classifications(
                {
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                }
            )

        # The lead line for the qualifying feature must carry the
        # Parcel_ID, not OBJECTID, as the prominent identifier.
        # OBJECTID appears as a parenthetical for traceability but
        # the natural ID is the one in bold.
        assert "**`07502103000`**" in text
        assert "(Parcel_ID;" in text
        # Section header tells the model which field to report.
        assert (
            "user-facing identifier in this layer is `Parcel_ID`"
            in text
        )
        assert "REPORT TO THE USER" in text
        # The dangerous old leading-OBJECTID format must not appear.
        assert "**OBJECTID 778**" not in text

    @pytest.mark.asyncio
    async def test_per_oid_fallback_recovers_attributes(self, plugin):
        # When the bulk attribute fetch fails (rate limit), the per-
        # OID fallback should silently recover the attributes so the
        # model NEVER sees raw OBJECTIDs without their parcel numbers
        # — that's the only way to stop weak models from reporting
        # the wrong identifier.
        cls_polys = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [0, 0], [1, 0], [1, 1], [0, 1], [0, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-1"},
            },
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [1, 0], [2, 0], [2, 1], [1, 1], [1, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-2M"},
            },
        ]

        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            # Two meta fetches: classification first, source second
            # (for the natural-ID pre-flight). Source includes
            # `Parcel_ID` so the pre-flight passes through.
            side_effect=[
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Parcel_ID"},
                    ],
                },
            ],
        ), patch.object(
            plugin, "_get_record_count", new_callable=AsyncMock,
            return_value=2,
        ), patch.object(
            plugin, "_paged_geojson_fetch", new_callable=AsyncMock,
            return_value=cls_polys,
        ):
            async def fake_post(url, data=None):
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                if (data or {}).get("objectIds"):
                    # Bulk attr fetch fails (the rate-limit shape).
                    resp.json.return_value = {"features": []}
                else:
                    # Spatial query side: both zones contain parcel 100.
                    resp.json.return_value = {"objectIds": [100]}
                return resp

            async def fake_get(url, params=None):
                # Per-OID fallback succeeds with a single record.
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                resp.json.return_value = {
                    "features": [
                        {
                            "attributes": {
                                "OBJECTID": 100,
                                "Parcel_ID": "07502103000",
                            }
                        }
                    ]
                }
                return resp

            plugin.client = Mock()
            plugin.client.post = fake_post
            plugin.client.get = fake_get

            text, _ = await plugin._find_features_spanning_classifications(
                {
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                }
            )

        # Fallback succeeded → render the entry with Parcel_ID in the
        # lead, NOT a CANNOT-RETURN refusal.
        assert "07502103000" in text
        assert "**`07502103000`**" in text
        assert "(Parcel_ID;" in text
        # Transparency: the response should note that fallback was used.
        assert "per-OID fallback" in text
        # The CANNOT-RETURN refusal MUST NOT appear when fallback
        # succeeded.
        assert "CANNOT RETURN PARCEL NUMBERS" not in text

    @pytest.mark.asyncio
    async def test_total_attribute_failure_refuses_to_list_oids(
        self, plugin
    ):
        # If even the per-OID fallback fails, refuse to list raw
        # OBJECTIDs. Weak models report them as parcel numbers no
        # matter how loud the warning is — the only safe move is to
        # not give them anything to mis-report.
        cls_polys = [
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [0, 0], [1, 0], [1, 1], [0, 1], [0, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-1"},
            },
            {
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [1, 0], [2, 0], [2, 1], [1, 1], [1, 0],
                    ]],
                },
                "properties": {"ZONE_CODE": "R-2M"},
            },
        ]

        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            # Two meta fetches: classification first, source second
            # (for the natural-ID pre-flight). Source includes
            # `Parcel_ID` so the pre-flight passes through.
            side_effect=[
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [{"name": "ZONE_CODE"}],
                },
                {
                    "geometryType": "esriGeometryPolygon",
                    "fields": [
                        {"name": "OBJECTID"},
                        {"name": "Parcel_ID"},
                    ],
                },
            ],
        ), patch.object(
            plugin, "_get_record_count", new_callable=AsyncMock,
            return_value=2,
        ), patch.object(
            plugin, "_paged_geojson_fetch", new_callable=AsyncMock,
            return_value=cls_polys,
        ):
            async def fake_post(url, data=None):
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                if (data or {}).get("objectIds"):
                    resp.json.return_value = {"features": []}
                else:
                    resp.json.return_value = {"objectIds": [100]}
                return resp

            async def fake_get(url, params=None):
                # Per-OID fallback also returns nothing.
                resp = Mock()
                resp.status_code = 200
                resp.raise_for_status = Mock()
                resp.json.return_value = {"features": []}
                return resp

            plugin.client = Mock()
            plugin.client.post = fake_post
            plugin.client.get = fake_get

            text, _ = await plugin._find_features_spanning_classifications(
                {
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                }
            )

        # The refusal must be unambiguous and must NOT list raw OIDs.
        assert "CANNOT RETURN PARCEL NUMBERS" in text
        assert "DO NOT report internal OBJECTIDs" in text
        # The qualifying OID 100 must NOT appear as a bullet/lead —
        # leaving it absent is what stops the model from mis-reporting.
        # (It's fine if "100" appears in totals text; the dangerous
        # form is "OBJECTID `100`" or "OBJECTID 100" as a leading
        # token.)
        assert "OBJECTID `100`" not in text
        assert "OBJECTID 100 " not in text
        assert "**OBJECTID 100**" not in text

    @pytest.mark.asyncio
    async def test_classification_must_be_polygon(self, plugin):
        with patch.object(
            plugin,
            "_resolve_layer_url",
            new_callable=AsyncMock,
            side_effect=[
                "https://example.com/source/0",
                "https://example.com/cls/0",
            ],
        ), patch.object(
            plugin,
            "_fetch_layer_meta",
            new_callable=AsyncMock,
            return_value={
                "geometryType": "esriGeometryPoint",
                "fields": [{"name": "ZONE_CODE"}],
            },
        ):
            with pytest.raises(
                ValueError,
                match="classification_item_id must point at a polygon",
            ):
                await plugin._find_features_spanning_classifications({
                    "source_item_id": "a" * 32,
                    "classification_item_id": "b" * 32,
                    "classification_field": "ZONE_CODE",
                })


class TestConfigSchema:
    def test_config_schema_valid(self):
        config = ExampleConfig(
            portal_base_url="https://muniorg.maps.arcgis.com/sharing/rest",
            gallery_group_id="c34ed10758ec4f4eb8aa6826ee5be3ff",
            org_id="Ce3DhLRthdwbHlfF",
            city_name="Municipality of Anchorage",
            gallery_url=(
                "https://muniorg.maps.arcgis.com/apps/instant/filtergallery/"
                "index.html?appid=4dac7569f1cc4beb9f22ce168c899a30"
            ),
            timeout=30,
        )
        assert config.city_name == "Municipality of Anchorage"
        assert config.org_id == "Ce3DhLRthdwbHlfF"
        assert config.timeout == 30

    def test_config_schema_rejects_extra_fields(self):
        with pytest.raises(ValidationError):
            ExampleConfig(
                portal_base_url="https://muniorg.maps.arcgis.com/sharing/rest",
                gallery_group_id="test",
                org_id="test",
                city_name="Test",
                gallery_url="https://example.com/gallery",
                unknown_field="oops",
            )

    def test_config_schema_strips_trailing_slash(self):
        config = ExampleConfig(
            portal_base_url="https://muniorg.maps.arcgis.com/sharing/rest/",
            gallery_group_id="test",
            org_id="test",
            city_name="Test",
            gallery_url="https://example.com/gallery",
        )
        assert config.portal_base_url == (
            "https://muniorg.maps.arcgis.com/sharing/rest"
        )

    def test_config_schema_rejects_invalid_url(self):
        with pytest.raises(ValidationError):
            ExampleConfig(
                portal_base_url="not-a-url",
                gallery_group_id="test",
                org_id="test",
                city_name="Test",
                gallery_url="https://example.com/gallery",
            )

    def test_config_schema_rejects_empty_portal_url(self):
        with pytest.raises(ValidationError):
            ExampleConfig(
                portal_base_url="",
                gallery_group_id="test",
                org_id="test",
                city_name="Test",
                gallery_url="https://example.com/gallery",
            )

    def test_config_schema_rejects_empty_gallery_url(self):
        with pytest.raises(ValidationError):
            ExampleConfig(
                portal_base_url="https://muniorg.maps.arcgis.com/sharing/rest",
                gallery_group_id="test",
                org_id="test",
                city_name="Test",
                gallery_url="",
            )


# ── Proximity buffer support ───────────────────────────────────────────


class TestLinearUnitNormalization:
    def test_aliases_canonicalize(self):
        f = ExamplePlugin._normalize_linear_unit
        assert f("mi") == "miles"
        assert f("Miles") == "miles"
        assert f(" FT ") == "feet"
        assert f("kilometre") == "kilometers"
        assert f(None) == "meters"
        assert f("") == "meters"

    def test_unknown_unit_rejected(self):
        with pytest.raises(ValueError, match="supported linear unit"):
            ExamplePlugin._normalize_linear_unit("furlongs")

    def test_esri_and_meter_maps_cover_same_keys(self):
        esri = set(ExamplePlugin._ESRI_LINEAR_UNITS)
        meters = set(ExamplePlugin._LINEAR_UNIT_TO_METERS)
        canonical = set(ExamplePlugin._LINEAR_UNIT_ALIASES.values())
        assert esri == meters == canonical


class TestPointToGeometryDistance:
    SQUARE = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
    }

    def test_point_inside_is_zero(self):
        d = ExamplePlugin._point_to_geometry_distance_m(
            self.SQUARE, (0.5, 0.5)
        )
        assert d == 0.0

    def test_point_just_outside_edge_metric(self):
        # 0.001 deg east of the x=1 edge at ~0.5 deg lat. Ground distance
        # ~= 0.001 * 111195 * cos(0.5 deg) ~= 111.2 m.
        d = ExamplePlugin._point_to_geometry_distance_m(
            self.SQUARE, (1.001, 0.5)
        )
        assert 110.0 < d < 112.5

    def test_nearest_is_corner_for_diagonal_point(self):
        # Point off the (1,1) corner: distance is to the corner, not an edge.
        d = ExamplePlugin._point_to_geometry_distance_m(
            self.SQUARE, (1.001, 1.001)
        )
        # ~ sqrt(2) * ~111 m at this latitude.
        assert 150.0 < d < 162.0


class TestSpatialQueryPolygonBuffer:
    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @pytest.mark.asyncio
    async def test_distance_and_units_passed_to_query(self, plugin):
        captured = {}

        async def fake_post(url, data=None):
            captured["url"] = url
            captured["data"] = data
            resp = Mock()
            resp.raise_for_status = Mock()
            resp.json.return_value = {"features": []}
            resp.headers = {"content-type": "application/json"}
            return resp

        plugin.client = Mock()
        plugin.client.post = AsyncMock(side_effect=fake_post)

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
                "type": "Feature Service",
            },
        ):
            await plugin.spatial_query_polygon(
                "c" * 32,
                filter_geometry={
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
                distance=0.5,
                units="miles",
            )

        assert captured["data"]["distance"] == "0.5"
        assert captured["data"]["units"] == "esriSRUnit_StatuteMile"

    @pytest.mark.asyncio
    async def test_zero_distance_sends_no_buffer(self, plugin):
        captured = {}

        async def fake_post(url, data=None):
            captured["data"] = data
            resp = Mock()
            resp.raise_for_status = Mock()
            resp.json.return_value = {"features": []}
            resp.headers = {"content-type": "application/json"}
            return resp

        plugin.client = Mock()
        plugin.client.post = AsyncMock(side_effect=fake_post)

        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={
                "url": "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
                "type": "Feature Service",
            },
        ):
            await plugin.spatial_query_polygon(
                "c" * 32,
                filter_geometry={
                    "type": "Polygon",
                    "coordinates": [
                        [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                    ],
                },
                distance=0,
            )

        assert "distance" not in captured["data"]
        assert "units" not in captured["data"]

    @pytest.mark.asyncio
    async def test_invalid_units_rejected(self, plugin):
        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={"url": "x", "type": "Feature Service"},
        ):
            with pytest.raises(ValueError, match="supported linear unit"):
                await plugin.spatial_query_polygon(
                    "c" * 32,
                    filter_geometry={
                        "type": "Polygon",
                        "coordinates": [
                            [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]
                        ],
                    },
                    distance=1,
                    units="furlongs",
                )


class TestFilterPolygonUnion:
    """Multi-feature filters must perform a REAL geometric union.

    Concatenated rings under the even-odd fill rule flip overlapping
    and adjacent regions into holes, so the filter region shrinks as
    container features are added -- targets inside individual
    containers get silently dropped (parity/invalid-union bug,
    2026-08-28)."""

    # Esri orientation: clockwise exteriors (negative shoelace area).
    SQ_A = [
        [0.0, 0.0], [0.0, 2.0], [2.0, 2.0], [2.0, 0.0], [0.0, 0.0],
    ]
    # Overlaps SQ_A on the unit square [1,2]x[1,2].
    SQ_B = [
        [1.0, 1.0], [1.0, 3.0], [3.0, 3.0], [3.0, 1.0], [1.0, 1.0],
    ]
    # Shares the x=2 edge with SQ_A (adjacent parcels).
    SQ_ADJ = [
        [2.0, 0.0], [2.0, 2.0], [4.0, 2.0], [4.0, 0.0], [2.0, 0.0],
    ]

    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    def test_overlapping_rings_union_without_parity_hole(self):
        out = ExamplePlugin._union_esri_rings(
            [self.SQ_A, self.SQ_B]
        )
        assert out is not None
        assert len(out) == 1
        # 4 + 4 - 1 overlap. Even-odd over the concatenated rings
        # would read 6 (the overlap flips into a hole).
        area = abs(ExamplePlugin._ring_area(out[0]))
        assert area == pytest.approx(7.0, rel=1e-6)
        # Output keeps Esri orientation: clockwise exterior.
        assert ExamplePlugin._ring_area(out[0]) < 0

    def test_adjacent_rings_dissolve(self):
        out = ExamplePlugin._union_esri_rings(
            [self.SQ_A, self.SQ_ADJ]
        )
        assert out is not None
        assert len(out) == 1
        area = abs(ExamplePlugin._ring_area(out[0]))
        assert area == pytest.approx(8.0, rel=1e-6)

    def test_disjoint_rings_survive(self):
        far = [
            [10.0, 10.0], [10.0, 11.0], [11.0, 11.0],
            [11.0, 10.0], [10.0, 10.0],
        ]
        out = ExamplePlugin._union_esri_rings([self.SQ_A, far])
        assert out is not None
        assert len(out) == 2
        total = sum(
            abs(ExamplePlugin._ring_area(r)) for r in out
        )
        assert total == pytest.approx(5.0, rel=1e-6)

    def test_degenerate_input_returns_none(self):
        assert ExamplePlugin._union_esri_rings([]) is None
        assert ExamplePlugin._union_esri_rings(
            [[[0.0, 0.0], [1.0, 1.0]]]
        ) is None

    # ── _fetch_filter_polygon end-to-end over a mocked client ────────

    LAYER_URL = (
        "https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0"
    )

    def _wire(self, plugin, count, pages):
        """Mock meta/count GETs and paged feature POSTs."""

        async def fake_get(url, params=None):
            resp = Mock()
            resp.raise_for_status = Mock()
            if params and params.get("returnCountOnly") == "true":
                resp.json.return_value = {"count": count}
            else:
                resp.json.return_value = {
                    "geometryType": "esriGeometryPolygon"
                }
            return resp

        async def fake_post(url, data=None):
            offset = int((data or {}).get("resultOffset") or 0)
            resp = Mock()
            resp.raise_for_status = Mock()
            resp.json.return_value = {
                "features": pages.get(offset, [])
            }
            return resp

        plugin.client = Mock()
        plugin.client.get = AsyncMock(side_effect=fake_get)
        plugin.client.post = AsyncMock(side_effect=fake_post)

    @pytest.mark.asyncio
    async def test_fetch_filter_polygon_unions_features(self, plugin):
        self._wire(plugin, count=2, pages={
            0: [
                {"geometry": {"rings": [self.SQ_A]}},
                {"geometry": {"rings": [self.SQ_B]}},
            ],
        })
        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={"url": self.LAYER_URL},
        ):
            out = await plugin._fetch_filter_polygon("c" * 32, "1=1")
        assert len(out["rings"]) == 1
        area = abs(ExamplePlugin._ring_area(out["rings"][0]))
        assert area == pytest.approx(7.0, rel=1e-6)

    @pytest.mark.asyncio
    async def test_single_feature_rings_pass_through(self, plugin):
        self._wire(plugin, count=1, pages={
            0: [{"geometry": {"rings": [self.SQ_A]}}],
        })
        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={"url": self.LAYER_URL},
        ):
            out = await plugin._fetch_filter_polygon("c" * 32, "1=1")
        # Untouched: no integer-grid rounding on the 1-feature path.
        assert out["rings"] == [self.SQ_A]

    @pytest.mark.asyncio
    async def test_over_cap_refuses_loudly(self, plugin):
        self._wire(plugin, count=5000, pages={})
        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={"url": self.LAYER_URL},
        ):
            with pytest.raises(ValueError, match="max is 2,000"):
                await plugin._fetch_filter_polygon("c" * 32, "1=1")
        # Refused before fetching any geometry.
        plugin.client.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_pages_past_old_50_feature_cap(self, plugin):
        # 120 disjoint unit squares served 60 per page: the old code
        # fetched a single page of 50 and silently dropped the rest.
        def sq(i):
            x = i * 3.0
            return [
                [x, 0.0], [x, 1.0], [x + 1.0, 1.0],
                [x + 1.0, 0.0], [x, 0.0],
            ]

        pages = {
            0: [{"geometry": {"rings": [sq(i)]}} for i in range(60)],
            60: [
                {"geometry": {"rings": [sq(i)]}}
                for i in range(60, 120)
            ],
        }
        self._wire(plugin, count=120, pages=pages)
        with patch.object(
            plugin,
            "get_dataset",
            new_callable=AsyncMock,
            return_value={"url": self.LAYER_URL},
        ):
            out = await plugin._fetch_filter_polygon("c" * 32, "1=1")
        assert plugin.client.post.await_count == 2
        assert len(out["rings"]) == 120


class TestAggregateByPolygonBuffer:
    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    # Single council: Midtown covering [0,0]-[2,2] near the equator so the
    # metric scale is easy to reason about.
    AGG = [
        {
            "group": "Midtown",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]],
            },
        }
    ]
    SOURCE_META = {
        "geometryType": "esriGeometryPoint",
        "fields": [{"name": "OBJECTID", "type": "esriFieldTypeOID"}],
    }
    # One point ~0.35 mi east of the x=2 edge (0.005 deg * 111195 * cos(1 deg)).
    SOURCE = [
        {"geometry": {"type": "Point", "coordinates": [2.005, 1.0]},
         "properties": {"OBJECTID": 1}}
    ]

    def _patches(self, plugin):
        return (
            patch.object(
                plugin, "_fetch_aggregation_polygons",
                new_callable=AsyncMock, return_value=self.AGG,
            ),
            patch.object(
                plugin, "_resolve_layer_url", new_callable=AsyncMock,
                return_value="https://services.arcgis.com/Ce3DhLRthdwbHlfF/FeatureServer/0",
            ),
            patch.object(
                plugin, "_fetch_layer_meta", new_callable=AsyncMock,
                return_value=self.SOURCE_META,
            ),
            patch.object(
                plugin, "_paged_geojson_fetch", new_callable=AsyncMock,
                return_value=self.SOURCE,
            ),
        )

    @pytest.mark.asyncio
    async def test_point_outside_unmatched_without_buffer(self, plugin):
        p1, p2, p3, p4 = self._patches(plugin)
        with p1, p2, p3, p4:
            text, _ = await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                }
            )
        assert "Unmatched:** 1" in text

    @pytest.mark.asyncio
    async def test_point_matched_within_half_mile_buffer(self, plugin):
        p1, p2, p3, p4 = self._patches(plugin)
        with p1, p2, p3, p4:
            text, _ = await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "buffer_distance": 0.5,
                    "buffer_units": "miles",
                }
            )
        assert "Unmatched:** 0" in text
        assert "Midtown" in text
        assert "0.5 miles" in text

    @pytest.mark.asyncio
    async def test_point_outside_tight_buffer_still_unmatched(self, plugin):
        # 0.1 mi buffer (~161 m) is far short of the ~620 m gap.
        p1, p2, p3, p4 = self._patches(plugin)
        with p1, p2, p3, p4:
            text, _ = await plugin._aggregate_by_polygon(
                {
                    "source_item_id": _SOURCE_ID,
                    "aggregation_item_id": _AGG_ID,
                    "group_by_field": "COUNCIL",
                    "buffer_distance": 0.1,
                    "buffer_units": "miles",
                }
            )
        assert "Unmatched:** 1" in text


class TestBufferToolSchemas:
    def test_spatial_query_polygon_exposes_distance_units(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        tool = next(
            t for t in plugin.get_tools() if t.name == "spatial_query_polygon"
        )
        props = tool.input_schema["properties"]
        assert "distance" in props
        assert "units" in props
        assert "miles" in props["units"]["enum"]

    def test_aggregate_exposes_buffer_params(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        tool = next(
            t for t in plugin.get_tools() if t.name == "aggregate_by_polygon"
        )
        props = tool.input_schema["properties"]
        assert "buffer_distance" in props
        assert "buffer_units" in props
        assert "miles" in props["buffer_units"]["enum"]

    def test_coverage_tool_schema(self, anchorage_config):
        plugin = ExamplePlugin(anchorage_config)
        plugin.plugin_config = ExampleConfig(**anchorage_config)
        tool = next(
            t for t in plugin.get_tools() if t.name == "coverage_by_polygon"
        )
        props = tool.input_schema["properties"]
        for p in (
            "target_item_id", "overlay_item_id", "target_id_field",
            "target_where", "max_coverage_pct", "min_coverage_pct",
        ):
            assert p in props, p
        assert tool.input_schema["required"] == [
            "target_item_id", "overlay_item_id", "target_id_field",
        ]


# ── coverage_by_polygon ────────────────────────────────────────────────


_COV_META = {
    "geometryType": "esriGeometryPolygon",
    "fields": [
        {"name": "Parcel_ID", "type": "esriFieldTypeString"},
        {"name": "Shape__Area", "type": "esriFieldTypeDouble"},
    ],
}
_SQUARE = {
    "type": "Polygon",
    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
}


def _cov_resp(cov_sum):
    r = Mock()
    r.status_code = 200
    r.raise_for_status = Mock()
    r.headers = {"content-type": "application/json"}
    r.json.return_value = {"features": [{"attributes": {"cov_sum": cov_sum}}]}
    return r


class TestCoverageByPolygon:
    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        return p

    @staticmethod
    def _target(pid, area, x0):
        # Unit-square parcel spanning x in [x0, x0+1], y in [0, 1].
        return {
            "properties": {"Parcel_ID": pid, "Shape__Area": area},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [[x0, 0], [x0 + 1, 0], [x0 + 1, 1], [x0, 1], [x0, 0]]
                ],
            },
        }

    @staticmethod
    def _bldg(oid, cx, area):
        # Small footprint centered at (cx, 0.5) -- its centroid lands in the
        # parcel covering that x. Shape__Area carries the footprint area.
        h = 0.1
        return {
            "type": "Feature",
            "id": oid,
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [cx - h, 0.5 - h], [cx + h, 0.5 - h],
                    [cx + h, 0.5 + h], [cx - h, 0.5 + h], [cx - h, 0.5 - h],
                ]],
            },
            "properties": {"Shape__Area": area},
        }

    def _patches(self, plugin, targets, overlay):
        """Patch resolution/meta and route _paged_geojson_fetch by layer."""
        def fake_fetch(layer_url, where, out_fields, limit,
                       extra_params=None, method="get"):
            return list(targets) if ("a" * 32) in layer_url else list(overlay)
        return (
            patch.object(
                plugin, "_resolve_layer_url", new_callable=AsyncMock,
                side_effect=lambda iid: f"https://services2.arcgis.com/x/{iid}/FeatureServer/0",
            ),
            patch.object(
                plugin, "_fetch_layer_meta", new_callable=AsyncMock,
                return_value=_COV_META,
            ),
            patch.object(
                plugin, "_paged_geojson_fetch", new_callable=AsyncMock,
                side_effect=fake_fetch,
            ),
            patch.object(
                plugin, "_safe_layer_meta", new_callable=AsyncMock,
                return_value={},
            ),
        )

    @pytest.mark.asyncio
    async def test_under_threshold_band(self, plugin):
        # footprint area 100 each; parcel areas drive coverage: A=10%, B=50%, C=100%.
        targets = [
            self._target("A", 1000.0, 0),
            self._target("B", 200.0, 2),
            self._target("C", 100.0, 4),
        ]
        overlay = [
            self._bldg(1, 0.5, 100.0),
            self._bldg(2, 2.5, 100.0),
            self._bldg(3, 4.5, 100.0),
        ]
        p1, p2, p3, p4 = self._patches(plugin, targets, overlay)
        with p1, p2, p3, p4:
            text, _ = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
                "target_where": "Land_Use='Religious'",
                "max_coverage_pct": 40,
            })
        # Only A (10%) is under 40%.
        assert "1 of 3 targets fall in the band" in text
        assert "coverage < 40%" in text
        assert "| A | 10.0% |" in text
        assert "| B |" not in text  # 50% excluded

    @pytest.mark.asyncio
    async def test_no_band_measures_all(self, plugin):
        targets = [self._target("A", 1000.0, 0), self._target("B", 200.0, 2)]
        overlay = [self._bldg(1, 0.5, 100.0), self._bldg(2, 2.5, 100.0)]
        p1, p2, p3, p4 = self._patches(plugin, targets, overlay)
        with p1, p2, p3, p4:
            text, _ = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
            })
        assert "2 of 2 targets fall in the band" in text
        assert "all (no coverage filter)" in text

    @pytest.mark.asyncio
    async def test_a_capped_run_is_not_presented_as_complete(self, plugin):
        """The headline read "N of 800 targets fall in the band" and the
        note under the table said the count was exact; the cap was the
        last italic line and the summary had no flag."""
        targets = [self._target("A", 1000.0, 0), self._target("B", 200.0, 2)]
        overlay = [self._bldg(1, 0.5, 100.0), self._bldg(2, 2.5, 100.0)]
        p1, p2, p3, p4 = self._patches(plugin, targets, overlay)
        with p1, p2, p3, p4:
            text, structured = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
                "max_targets": 2,
            })
        assert text.index("**PARTIAL: more than 2 targets") < text.index(
            "2 of 2 measured targets fall in the band"
        )
        assert structured["summary"]["truncated"] is True
        codes = [c["code"] for c in structured["caveats"]]
        assert "target_cap_reached" in codes
        # A complete run says neither.
        p1, p2, p3, p4 = self._patches(plugin, targets, overlay)
        with p1, p2, p3, p4:
            text, structured = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
            })
        assert "PARTIAL" not in text
        assert structured["summary"]["truncated"] is False

    @pytest.mark.asyncio
    async def test_band_min_and_max(self, plugin):
        targets = [
            self._target("A", 1000.0, 0),  # 10%
            self._target("B", 200.0, 2),   # 50%
            self._target("C", 100.0, 4),   # 100%
        ]
        overlay = [
            self._bldg(1, 0.5, 100.0),
            self._bldg(2, 2.5, 100.0),
            self._bldg(3, 4.5, 100.0),
        ]
        p1, p2, p3, p4 = self._patches(plugin, targets, overlay)
        with p1, p2, p3, p4:
            text, _ = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
                "min_coverage_pct": 20,
                "max_coverage_pct": 80,
            })
        # B (50%) only: A below min, C above max.
        assert "1 of 3 targets fall in the band" in text
        assert "20% <= coverage < 80%" in text

    @pytest.mark.asyncio
    async def test_zero_coverage_caveat(self, plugin):
        # Parcel with no footprint anywhere near it -> 0% coverage.
        targets = [self._target("A", 1000.0, 0)]
        p1, p2, p3, p4 = self._patches(plugin, targets, [])
        with p1, p2, p3, p4:
            text, _ = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
                "max_coverage_pct": 40,
            })
        assert "0% coverage" in text
        assert "| A | 0.0% |" in text

    @pytest.mark.asyncio
    async def test_zero_area_target_skipped(self, plugin):
        targets = [self._target("A", 1000.0, 0), self._target("B", 0.0, 2)]
        overlay = [self._bldg(1, 0.5, 100.0)]
        p1, p2, p3, p4 = self._patches(plugin, targets, overlay)
        with p1, p2, p3, p4:
            text, _ = await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
            })
        assert "Targets measured:** 1" in text
        assert "skipped" in text.lower()

    @pytest.mark.asyncio
    async def test_rejects_unknown_id_field(self, plugin):
        p1, p2, p3, p4 = self._patches(plugin, [], [])
        with p1, p2, p3, p4:
            with pytest.raises(ValueError, match="target_id_field"):
                await plugin._coverage_by_polygon({
                    "target_item_id": "a" * 32,
                    "overlay_item_id": "b" * 32,
                    "target_id_field": "NOT_A_FIELD",
                })

    @pytest.mark.asyncio
    async def test_rejects_inverted_band(self, plugin):
        with pytest.raises(ValueError, match="less than"):
            await plugin._coverage_by_polygon({
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
                "min_coverage_pct": 80,
                "max_coverage_pct": 40,
            })

    @pytest.mark.asyncio
    async def test_rejects_non_polygon_overlay(self, plugin):
        point_meta = {"geometryType": "esriGeometryPoint", "fields": []}
        with patch.object(
            plugin, "_resolve_layer_url", new_callable=AsyncMock,
            side_effect=lambda iid: f"https://x/{iid}/0",
        ), patch.object(
            plugin, "_fetch_layer_meta", new_callable=AsyncMock,
            side_effect=[_COV_META, point_meta],
        ):
            with pytest.raises(ValueError, match="overlay_item_id must be a polygon"):
                await plugin._coverage_by_polygon({
                    "target_item_id": "a" * 32,
                    "overlay_item_id": "b" * 32,
                    "target_id_field": "Parcel_ID",
                })


# ── transient-error retry hardening ────────────────────────────────────


def _json_resp(payload, status=200):
    r = Mock()
    r.status_code = status
    r.text = str(payload)
    r.json.return_value = payload
    r.headers = {"content-type": "application/json"}
    return r


class TestArcgisRetry:
    @pytest.fixture
    def plugin(self, anchorage_config):
        p = ExamplePlugin(anchorage_config)
        p.plugin_config = ExampleConfig(**anchorage_config)
        p.ARCGIS_RETRY_BACKOFF_S = 0  # no real sleeping in tests
        return p

    def test_error_text_never_empty(self):
        f = ExamplePlugin._arcgis_error_text
        assert f({"code": 500, "message": ""}).strip()  # non-empty
        assert f({}).strip()
        full = f({"code": 400, "message": "boom", "details": ["bad field"]})
        assert "code 400" in full and "boom" in full and "bad field" in full

    def test_transient_classification(self):
        t = ExamplePlugin._is_transient_arcgis_error
        assert t({"code": 500, "message": ""}) is True
        assert t({"code": 503, "message": "busy"}) is True
        assert t({"message": ""}) is True            # empty msg
        assert t({"code": 400, "message": "Invalid field 'x'"}) is False

    @pytest.mark.asyncio
    async def test_retries_transient_then_succeeds(self, plugin):
        bad = _json_resp({"error": {"code": 500, "message": ""}})
        good = _json_resp({"features": [1, 2]})
        plugin.client = Mock()
        plugin.client.get = AsyncMock(side_effect=[bad, good])
        out = await plugin._request_json_with_retry("http://x/query", params={})
        assert out == {"features": [1, 2]}
        assert plugin.client.get.await_count == 2

    @pytest.mark.asyncio
    async def test_clear_error_after_max_attempts(self, plugin):
        bad = _json_resp({"error": {"code": 500, "message": ""}})
        plugin.client = Mock()
        plugin.client.get = AsyncMock(return_value=bad)
        with pytest.raises(RuntimeError, match="after 3 attempt"):
            await plugin._request_json_with_retry("http://x/query")
        assert plugin.client.get.await_count == 3

    @pytest.mark.asyncio
    async def test_non_transient_raises_immediately(self, plugin):
        bad = _json_resp({"error": {"code": 400, "message": "Invalid field 'foo'"}})
        plugin.client = Mock()
        plugin.client.get = AsyncMock(return_value=bad)
        with pytest.raises(RuntimeError, match="Invalid field"):
            await plugin._request_json_with_retry("http://x/query")
        assert plugin.client.get.await_count == 1

    @pytest.mark.asyncio
    async def test_network_error_retried(self, plugin):
        good = _json_resp({"ok": True})
        plugin.client = Mock()
        plugin.client.get = AsyncMock(
            side_effect=[httpx.ConnectError("boom"), good]
        )
        out = await plugin._request_json_with_retry("http://x")
        assert out == {"ok": True}
        assert plugin.client.get.await_count == 2

    @pytest.mark.asyncio
    async def test_http_4xx_raises_immediately(self, plugin):
        plugin.client = Mock()
        plugin.client.get = AsyncMock(return_value=_json_resp({}, status=404))
        with pytest.raises(RuntimeError, match="HTTP 404"):
            await plugin._request_json_with_retry("http://x")
        assert plugin.client.get.await_count == 1

    @pytest.mark.asyncio
    async def test_http_5xx_retried(self, plugin):
        good = _json_resp({"ok": True})
        plugin.client = Mock()
        plugin.client.post = AsyncMock(
            side_effect=[_json_resp({}, status=503), good]
        )
        out = await plugin._request_json_with_retry(
            "http://x", method="post", data={}
        )
        assert out == {"ok": True}
        assert plugin.client.post.await_count == 2


# ── footprint_for_parcel ───────────────────────────────────────────────


def _fp_parcel_attrs(**overrides):
    """Baseline parcel attributes for footprint_for_parcel tests.

    Geometry defaults to a 20x20m square (400 m2 = ~4,306 sqft), so
    Lot_Size=4306 keeps the mapped-vs-assessor cross-check quiet.
    """
    attrs = {
        "Parcel_ID": "00326477000",
        "GIS_ParcelNum11": "00326477000",
        "Parcel_Address": "1820 PARKSIDE DR",
        "Property_Type": "Residential",
        "Land_Use": "Residential 1 Family",
        "Total_Living_Units": 1,
        "Lot_Size": 4306,
        "Zoning_District": "R2D",
        "Grid_Map": "SW1433",
        "Condo_Unit_Number": None,
        "Parcel_ID_URL": "https://property.muni.org/x?pin=00326477000",
    }
    attrs.update(overrides)
    return attrs


_FP_SQUARE_RINGS = [[[0, 0], [0, 20], [20, 20], [20, 0], [0, 0]]]


def _fp_building(coords):
    return {
        "geometry": {"type": "Polygon", "coordinates": coords},
        "properties": {"OBJECTID": 1, "Category": "General"},
    }


async def _fp_run(
    plugin, parcel_features, bldg_features, parcel_id="00326477000"
):
    """Run _footprint_for_parcel with the upstream calls mocked out."""
    with patch.object(
        plugin,
        "_resolve_layer_url",
        new_callable=AsyncMock,
        return_value="https://services2.arcgis.com/x/FeatureServer/0",
    ), patch.object(
        plugin,
        "_request_json_with_retry",
        new_callable=AsyncMock,
        return_value={"features": parcel_features},
    ), patch.object(
        plugin,
        "_paged_geojson_fetch",
        new_callable=AsyncMock,
        return_value=bldg_features,
    ):
        # Prose only: these tests assert on the rendering. The
        # structured half is covered in test_structured_output.py.
        text, _ = await plugin._footprint_for_parcel(
            {"parcel_id": parcel_id}
        )
        return text


