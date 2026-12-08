"""Findings from the 2026-12-07 review of production use.

* The data tools read layer 0 of a service and could not be pointed at
  another layer: AnchorageSchoolDistrict_Hosted answered "how many" with
  the 94 school points, and its three attendance-area layers were
  unreachable.
* A count request that failed left a full page looking like the whole
  set.
* query_data on a Web Map (portal record has "url": null) raised
  "'NoneType' object has no attribute 'rstrip'".
* A layer queried while its publisher reloads it answers with too few
  rows or none: Addresses_Hosted reported 36,000 of 129,700 rows and
  "no records" for Lake Otis Parkway on 2026-11-25 03:16 UTC.
* A plain Intersects test counted a parcel that shares an edge with a
  zone as being in it.
"""

import json
import time
from unittest.mock import AsyncMock, Mock

import pytest
from jsonschema import Draft202012Validator

from tests.profile import ExampleConfig, ExamplePlugin

ORG = "Ce3DhLRthdwbHlfF"
ITEM = "2de9048dd9434d1cbd1a91d66c6d3593"
ROOT = (
    f"https://services2.arcgis.com/{ORG}/arcgis/rest/services/"
    "Schools/FeatureServer"
)
SERVICE = {
    "layers": [
        {"id": 0, "name": "Schools", "geometryType": "esriGeometryPoint"},
        {
            "id": 1,
            "name": "Elementary Areas",
            "geometryType": "esriGeometryPolygon",
        },
        {
            "id": 2,
            "name": "Middle Areas",
            "geometryType": "esriGeometryPolygon",
        },
    ],
    "tables": [],
}


def _layer(geometry="esriGeometryPolygon", schema_edit_age_s=None):
    meta = {
        "geometryType": geometry,
        "objectIdField": "OBJECTID",
        "fields": [
            {"name": "OBJECTID", "type": "esriFieldTypeOID"},
            {"name": "NAME", "type": "esriFieldTypeString"},
        ],
    }
    if schema_edit_age_s is not None:
        meta["editingInfo"] = {
            "schemaLastEditDate": int(
                (time.time() - schema_edit_age_s) * 1000
            )
        }
    return meta


def _resp(payload):
    r = Mock()
    r.status_code = 200
    r.text = json.dumps(payload)
    r.json.return_value = payload
    r.headers = {"content-type": "application/json"}
    return r


class Upstream:
    """A fake ArcGIS service: routes by URL, records every request."""

    def __init__(self, rows=3, count=..., service=SERVICE, layer=None):
        self.rows = rows
        self.count = rows if count is ... else count
        self.service = service
        self.layer = layer or _layer()
        self.calls = []

    async def __call__(self, method, url, params=None, data=None, **kw):
        sent = dict(params or data or {})
        self.calls.append((url, sent))
        if url == ROOT:
            return _resp(self.service)
        if url.endswith("/query"):
            if sent.get("returnCountOnly") == "true":
                if self.count is None:
                    return _resp({"error": {"code": 500, "message": "x"}})
                return _resp({"count": self.count})
            n = min(self.rows, int(sent.get("resultRecordCount", self.rows)))
            return _resp(
                {
                    "features": [
                        {"attributes": {"OBJECTID": i, "NAME": f"n{i}"}}
                        for i in range(n)
                    ]
                }
            )
        return _resp(self.layer)

    def queried(self):
        return [u for u, _ in self.calls if u.endswith("/query")]


@pytest.fixture
def plugin():
    cfg = {
        "portal_base_url": "https://muniorg.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "c34ed10758ec4f4eb8aa6826ee5be3ff",
        "org_id": ORG,
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.org/gallery",
        "timeout": 20,
    }
    p = ExamplePlugin(cfg)
    p.plugin_config = ExampleConfig(**cfg)
    p.ARCGIS_RETRY_BACKOFF_S = 0
    p.client = Mock()
    p.get_dataset = AsyncMock(
        return_value={"url": ROOT, "type": "Feature Service"}
    )
    return p


def _codes(result):
    return [c["code"] for c in result.structured_content["caveats"]]


def _text(result):
    return result.content[0]["text"]


# ── layer_index ───────────────────────────────────────────────────────


class TestLayerIndex:
    def test_the_data_tools_declare_it(self, plugin):
        tools = {t.name: t for t in plugin.get_tools()}
        for name in ExamplePlugin.LAYER_INDEX_TOOLS:
            prop = tools[name].input_schema["properties"]["layer_index"]
            assert prop["type"] == "integer", name

    @pytest.mark.asyncio
    async def test_query_data_reads_the_layer_asked_for(self, plugin):
        up = Upstream()
        plugin._send = up
        result = await plugin.execute_tool(
            "query_data", {"item_id": ITEM, "layer_index": 2}
        )
        assert result.success, result.error_message
        assert up.queried() and all(
            u == f"{ROOT}/2/query" for u in up.queried()
        )
        # Asked for by number: nothing was defaulted, so no note.
        assert "other_layers" not in _codes(result)

    @pytest.mark.asyncio
    async def test_default_layer_of_a_multi_layer_service_says_so(
        self, plugin
    ):
        plugin._send = Upstream()
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert result.success, result.error_message
        Draft202012Validator(
            ExamplePlugin.QUERY_RESULT_OUTPUT_SCHEMA
        ).validate(result.structured_content)
        (note,) = [
            c
            for c in result.structured_content["caveats"]
            if c["code"] == "other_layers"
        ]
        assert note["count"] == 2
        assert "1 (Elementary Areas)" in note["message"]
        assert "layer_index" in _text(result)

    @pytest.mark.asyncio
    async def test_single_layer_service_carries_no_note(self, plugin):
        plugin._send = Upstream(
            service={"layers": [{"id": 0, "name": "Only"}], "tables": []}
        )
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert result.success
        assert "other_layers" not in _codes(result)

    @pytest.mark.asyncio
    async def test_an_index_the_service_lacks_names_the_ones_it_has(
        self, plugin
    ):
        plugin._send = Upstream()
        result = await plugin.execute_tool(
            "query_data", {"item_id": ITEM, "layer_index": 7}
        )
        assert not result.success
        assert "layer_index 7 does not exist" in result.error_message
        assert "2 (Middle Areas)" in result.error_message

    @pytest.mark.asyncio
    async def test_point_lookup_on_a_point_layer_points_at_the_others(
        self, plugin
    ):
        plugin._send = Upstream(layer=_layer("esriGeometryPoint"))
        result = await plugin.execute_tool(
            "spatial_query_point",
            {"item_id": ITEM, "lon": -149.9, "lat": 61.2},
        )
        assert not result.success
        assert "requires a polygon layer" in result.error_message
        assert "1 (Elementary Areas, Polygon)" in result.error_message
        assert "layer_index" in result.error_message

    @pytest.mark.asyncio
    async def test_spatial_and_distinct_tools_take_it_too(self, plugin):
        up = Upstream()
        plugin._send = up
        point = await plugin.execute_tool(
            "spatial_query_point",
            {"item_id": ITEM, "lon": -149.9, "lat": 61.2, "layer_index": 1},
        )
        assert point.success, point.error_message
        distinct = await plugin.execute_tool(
            "get_distinct_values",
            {"item_id": ITEM, "field": "NAME", "layer_index": 1},
        )
        assert distinct.success, distinct.error_message
        assert set(up.queried()) == {f"{ROOT}/1/query"}


# ── a failed count must not hide a cut page ───────────────────────────


class TestLayerIndexIsNotSilentlyDropped:
    """Six tools ignored a layer_index they were given and read layer
    0, while the hints said it worked on "the other data tools"."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "tool",
        [
            "aggregate_by_polygon",
            "coverage_by_polygon",
            "filter_by_polygon",
            "find_features_spanning_classifications",
        ],
    )
    async def test_a_tool_without_it_refuses(self, plugin, tool):
        plugin._send = Upstream()
        result = await plugin.execute_tool(tool, {"layer_index": 2})
        assert not result.success
        # These work on two layers and take one index for each.
        for index_arg, _ in ExamplePlugin.ITEM_LAYER_INDEX_ARGS[tool]:
            assert index_arg in result.error_message
        assert "instead of layer_index" in result.error_message
        assert not plugin._send.calls

    @pytest.mark.asyncio
    async def test_a_tool_with_no_layer_argument_refuses(self, plugin):
        plugin._send = Upstream()
        result = await plugin.execute_tool(
            "find_gis_content", {"topic": "parks", "layer_index": 2}
        )
        assert not result.success
        assert "does not take layer_index" in result.error_message
        for name in ExamplePlugin.LAYER_INDEX_TOOLS | {"get_layer_schema"}:
            assert name in result.error_message
        assert not plugin._send.calls

    @pytest.mark.asyncio
    async def test_a_null_layer_index_is_not_an_argument(self, plugin):
        plugin._send = Upstream()
        result = await plugin.execute_tool(
            "filter_by_polygon", {"layer_index": None}
        )
        assert "instead of layer_index" not in (result.error_message or "")

    @pytest.mark.asyncio
    async def test_tools_that_take_it_still_do(self, plugin):
        plugin._send = Upstream()
        result = await plugin.execute_tool(
            "query_data", {"item_id": ITEM, "layer_index": 1}
        )
        assert result.success, result.error_message


class TestFailedCount:
    @pytest.mark.asyncio
    async def test_full_page_without_a_count_is_flagged(self, plugin):
        plugin._send = Upstream(rows=5000, count=None)
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert result.success
        s = result.structured_content
        assert s["summary"]["returned"] == 25
        assert s["summary"]["truncated"] is True
        assert "limit_reached" in _codes(result)

    @pytest.mark.asyncio
    async def test_explicit_limit_filled_without_a_count_is_flagged(
        self, plugin
    ):
        plugin._send = Upstream(rows=5000, count=None)
        result = await plugin.execute_tool(
            "query_data", {"item_id": ITEM, "limit": 1000}
        )
        assert result.structured_content["summary"]["truncated"] is True

    @pytest.mark.asyncio
    async def test_short_page_without_a_count_is_not(self, plugin):
        plugin._send = Upstream(rows=4, count=None)
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert result.structured_content["summary"]["truncated"] is False
        assert "limit_reached" not in _codes(result)


# ── items with no service URL ─────────────────────────────────────────


class TestItemWithoutUrl:
    @pytest.mark.asyncio
    async def test_web_map_gets_the_not_queryable_message(self, plugin):
        plugin.get_dataset = AsyncMock(
            return_value={"url": None, "type": "Web Map"}
        )
        plugin._send = Upstream()
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert not result.success
        assert "not a queryable" in result.error_message
        assert "rstrip" not in result.error_message


# ── a layer being reloaded ────────────────────────────────────────────


class TestLayerReloading:
    def test_stamp_inside_the_window(self):
        now = 1_800_000_000.0
        meta = {"editingInfo": {"schemaLastEditDate": (now - 300) * 1000}}
        caveat = ExamplePlugin._reload_caveat_from(meta, now=now)
        assert caveat["code"] == "layer_reloading"
        assert "5 minute(s) ago" in caveat["message"]

    @pytest.mark.parametrize(
        "meta",
        [
            {},
            {"editingInfo": {}},
            {"editingInfo": {"schemaLastEditDate": None}},
            {"editingInfo": {"schemaLastEditDate": (1.8e9 - 7200) * 1000}},
            # A clock that disagrees with the server is not a reload.
            {"editingInfo": {"schemaLastEditDate": (1.8e9 + 600) * 1000}},
        ],
    )
    def test_no_caveat_otherwise(self, meta):
        assert ExamplePlugin._reload_caveat_from(meta, now=1.8e9) is None

    @pytest.mark.asyncio
    async def test_query_during_a_reload_is_qualified(self, plugin):
        plugin._send = Upstream(rows=0, layer=_layer(schema_edit_age_s=120))
        result = await plugin.execute_tool(
            "query_data", {"item_id": ITEM, "where": "NAME='LAKE OTIS'"}
        )
        assert result.success
        assert "layer_reloading" in _codes(result)
        assert "republished" in _text(result)

    @pytest.mark.asyncio
    async def test_settled_layer_is_not(self, plugin):
        plugin._send = Upstream(layer=_layer(schema_edit_age_s=86400))
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert "layer_reloading" not in _codes(result)

    @pytest.mark.asyncio
    async def test_empty_result_rereads_metadata_cached_before_the_reload(
        self, plugin
    ):
        up = Upstream(rows=0, layer=_layer(schema_edit_age_s=86400))
        plugin._send = up
        await plugin.execute_tool("query_data", {"item_id": ITEM})
        # The reload starts; the copy in the cache predates it.
        up.layer = _layer(schema_edit_age_s=30)
        url = f"{ROOT}/0"
        expires, data = plugin._meta_cache[url]
        plugin._meta_cache[url] = (expires - 600, data)
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert "layer_reloading" in _codes(result)


# ── sharing an edge is not being inside ───────────────────────────────


def _square(lon, lat, half_deg_lat):
    # About square on the ground at 61 N: 1 deg lon ~ half of 1 deg lat.
    dy, dx = half_deg_lat, half_deg_lat * 2.06
    return [
        [lon - dx, lat - dy],
        [lon - dx, lat + dy],
        [lon + dx, lat + dy],
        [lon + dx, lat - dy],
        [lon - dx, lat - dy],
    ]


def _span_m(ring):
    ys = [p[1] for p in ring]
    return (max(ys) - min(ys)) * 110574.0


class TestEdgeTolerance:
    def test_inset_moves_every_edge_in(self):
        ring = _square(-149.9, 61.2, 0.0009)  # ~200 m across
        (out,) = ExamplePlugin._inset_esri_rings([ring], 8.0)
        assert out[0] == out[-1]
        assert _span_m(out) == pytest.approx(_span_m(ring) - 16.0, abs=0.5)

    def test_winding_does_not_matter(self):
        ring = _square(-149.9, 61.2, 0.0009)
        a = ExamplePlugin._inset_esri_rings([ring], 8.0)
        b = ExamplePlugin._inset_esri_rings([ring[::-1]], 8.0)
        assert _span_m(a[0]) == pytest.approx(_span_m(b[0]), abs=0.01)

    def test_polygon_too_thin_to_shrink_returns_none(self):
        ring = _square(-149.9, 61.2, 0.00004)  # ~9 m across
        assert ExamplePlugin._inset_esri_rings([ring], 8.0) is None

    def test_points_get_no_tolerance(self, plugin):
        assert plugin._edge_tolerance_of(_layer("esriGeometryPoint")) == 0
        assert plugin._edge_tolerance_of({}) == 0
        assert (
            plugin._edge_tolerance_of(_layer("esriGeometryPolygon"))
            == ExamplePlugin.EDGE_TOLERANCE_M
        )

    @pytest.mark.asyncio
    async def test_filter_by_polygon_tests_against_the_inset_area(
        self, plugin
    ):
        ring = _square(-149.9, 61.2, 0.0009)
        plugin._fetch_filter_polygon = AsyncMock(
            return_value={
                "rings": [ring],
                "spatialReference": {"wkid": 4326},
            }
        )
        up = Upstream()
        plugin._send = up
        info = {}
        await plugin.spatial_query_polygon(
            ITEM,
            filter_item_id="f" * 32,
            info=info,
            edge_tolerance=True,
        )
        assert info["edge_tolerance_m"] == ExamplePlugin.EDGE_TOLERANCE_M
        sent = next(
            json.loads(p["geometry"])
            for u, p in up.calls
            if u.endswith("/query") and "geometry" in p
        )
        assert _span_m(sent["rings"][0]) < _span_m(ring) - 15.0

    @pytest.mark.asyncio
    async def test_plain_spatial_query_is_unchanged(self, plugin):
        ring = _square(-149.9, 61.2, 0.0009)
        plugin._fetch_filter_polygon = AsyncMock(
            return_value={
                "rings": [ring],
                "spatialReference": {"wkid": 4326},
            }
        )
        up = Upstream()
        plugin._send = up
        await plugin.spatial_query_polygon(ITEM, filter_item_id="f" * 32)
        sent = next(
            json.loads(p["geometry"])
            for u, p in up.calls
            if u.endswith("/query") and "geometry" in p
        )
        assert sent["rings"] == [ring]
