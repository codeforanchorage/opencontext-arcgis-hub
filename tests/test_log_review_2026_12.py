"""Findings from the 2026-12-14 review of a week of Anchorage GIS logs.

  * search_layers_by_field with no service_keyword used the field
    keyword as the service filter: 'ROW' matched no service title, so
    nothing was inspected and the answer said "No services found
    matching 'row'. Try a different service_keyword" to a caller who
    had given none;
  * find_gis_content listed the gallery viewers before the data
    layers, so a caller asking for a few results read four apps before
    the first layer it could query.
"""

from unittest.mock import AsyncMock, Mock

import pytest
from jsonschema import Draft202012Validator

from tests.profile import ExampleConfig, ExamplePlugin

SVC = "https://services.arcgis.com/org123/arcgis/rest/services"


@pytest.fixture
def plugin():
    config = {
        "portal_base_url": "https://example.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "abc123",
        "org_id": "org123",
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.com/gallery",
        "timeout": 30,
    }
    p = ExamplePlugin(config)
    p.plugin_config = ExampleConfig(**config)
    return p


def _service(name, item_id):
    return {
        "id": item_id,
        "title": name,
        "type": "Feature Service",
        "url": f"{SVC}/{name}/FeatureServer",
    }


def _valid(schema, instance):
    errors = list(Draft202012Validator(schema).iter_errors(instance))
    assert not errors, [e.message for e in errors]


def _meta_send(fields_by_service):
    """A `_send` that serves service roots and layer 0 metadata."""

    async def send(method, url, **kwargs):
        resp = Mock()
        for name, fields in fields_by_service.items():
            if url.endswith(f"/{name}/FeatureServer"):
                resp.json.return_value = {"layers": [{"id": 0}]}
                return resp
            if url.endswith(f"/{name}/FeatureServer/0"):
                resp.json.return_value = {
                    "name": name,
                    "fields": [
                        {"name": f, "alias": f, "type": "esriFieldTypeString"}
                        for f in fields
                    ],
                }
                return resp
        resp.json.return_value = {"error": {"message": "not found"}}
        return resp

    return send


class TestSearchLayersByFieldWithoutServiceKeyword:
    @pytest.mark.asyncio
    async def test_most_viewed_services_are_inspected(self, plugin):
        easements = _service("Easements", "1" * 32)
        parks = _service("Parks", "2" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            # No service mentions 'row' in its own text.
            if sort_field == "numViews":
                return [easements, parks]
            return []

        plugin._run_search = AsyncMock(side_effect=run_search)
        plugin._send = AsyncMock(
            side_effect=_meta_send(
                {"Easements": ["OBJECTID", "ROW_WIDTH"], "Parks": ["Name"]}
            )
        )
        text, structured = await plugin._search_layers_by_field(
            {"field_keyword": "ROW"}
        )
        _valid(ExamplePlugin.FIELD_SEARCH_OUTPUT_SCHEMA, structured)
        assert structured["summary"]["services_inspected"] == 2
        (match,) = structured["matches"]
        assert match["title"] == "Easements"
        assert match["matching_fields"][0]["name"] == "ROW_WIDTH"
        assert "No services found" not in text
        assert "most-viewed" in text

    @pytest.mark.asyncio
    async def test_named_services_come_first_and_are_not_repeated(
        self, plugin
    ):
        streets = _service("Street_Owners", "1" * 32)
        parks = _service("Parks", "2" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            if sort_field == "numViews":
                return [parks, streets]
            return [streets]

        plugin._run_search = AsyncMock(side_effect=run_search)
        plugin._send = AsyncMock(
            side_effect=_meta_send(
                {"Street_Owners": ["OWNER"], "Parks": ["Name"]}
            )
        )
        _, structured = await plugin._search_layers_by_field(
            {"field_keyword": "owner"}
        )
        assert [i["title"] for i in structured["inspected"]] == [
            "Street_Owners",
            "Parks",
        ]

    @pytest.mark.asyncio
    async def test_no_match_does_not_blame_a_keyword_never_given(
        self, plugin
    ):
        async def run_search(q, limit, sort_field="relevance"):
            if sort_field == "numViews":
                return [_service("Parks", "2" * 32)]
            return []

        plugin._run_search = AsyncMock(side_effect=run_search)
        plugin._send = AsyncMock(
            side_effect=_meta_send({"Parks": ["Name"]})
        )
        text, structured = await plugin._search_layers_by_field(
            {"field_keyword": "ROW"}
        )
        _valid(ExamplePlugin.FIELD_SEARCH_OUTPUT_SCHEMA, structured)
        (caveat,) = structured["caveats"]
        assert caveat["code"] == "no_matching_fields"
        for message in (text, caveat["message"]):
            assert "Try a different" not in message
            assert "not ruled out" in message
            assert "service_keyword" in message

    @pytest.mark.asyncio
    async def test_a_service_keyword_is_the_only_pool(self, plugin):
        plugin._run_search = AsyncMock(return_value=[])
        text, structured = await plugin._search_layers_by_field(
            {"field_keyword": "owner", "service_keyword": "zzz"}
        )
        assert plugin._run_search.await_count == 1
        assert "No services found matching 'zzz'" in text
        assert structured["caveats"][0]["code"] == "no_services_found"

    @pytest.mark.asyncio
    async def test_a_failed_fill_keeps_the_named_services(self, plugin):
        streets = _service("Street_Owners", "1" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            if sort_field == "numViews":
                raise RuntimeError("portal down")
            return [streets]

        plugin._run_search = AsyncMock(side_effect=run_search)
        plugin._send = AsyncMock(
            side_effect=_meta_send({"Street_Owners": ["OWNER"]})
        )
        _, structured = await plugin._search_layers_by_field(
            {"field_keyword": "owner"}
        )
        assert structured["summary"]["layers_matched"] == 1


class TestFindGisContentListsLayersFirst:
    @pytest.mark.asyncio
    async def test_layers_precede_viewers(self, plugin):
        viewer = {
            "id": "a" * 32,
            "title": "Zoning Viewer",
            "type": "Web Experience",
            "url": "https://experience.arcgis.com/experience/a",
        }
        layer = _service("Zoning_Hosted", "1" * 32)
        # First call is the gallery search, second the layer search.
        plugin._run_search = AsyncMock(side_effect=[[viewer], [layer]])
        text, structured = await plugin._find_gis_content(
            {"topic": "zoning", "limit": 4}
        )
        _valid(ExamplePlugin.ITEM_SEARCH_OUTPUT_SCHEMA, structured)
        assert [i["title"] for i in structured["items"]] == [
            "Zoning_Hosted",
            "Zoning Viewer",
        ]
        assert text.index("Zoning_Hosted") < text.index("Zoning Viewer")
        assert text.index("QUERYABLE") < text.index(
            plugin.TEXT["gallery_section_title"]
        )

    def test_limit_is_documented_as_per_source(self, plugin):
        (tool,) = [
            t for t in plugin.get_tools() if t.name == "find_gis_content"
        ]
        description = tool.input_schema["properties"]["limit"]["description"]
        assert "EACH" in description and "listed first" in description


# ── Round two: fixes 5 to 9 and 11 of the same review ─────────────────
#
#   * multi-word topics missed the obvious layer ("street owners",
#     "right of way");
#   * a WHERE clause over 2,000 characters was refused;
#   * a layer's title passed as item_id was refused;
#   * spatial_query_point with a distance gave neither distances nor an
#     order, so callers narrowed the distance call after call;
#   * a line or a point could not be the filter of
#     spatial_query_polygon, so callers drew thin rectangles;
#   * a layer's banner of counting traps led every one-record answer.

import httpx  # noqa: E402

from arcgis_hub.where_validator import WhereValidator  # noqa: E402
from core.interfaces import ToolInputError  # noqa: E402

ITEM = "9" * 32
LAYER_URL = f"{SVC}/Streets/FeatureServer/0"


def _resp(payload):
    r = Mock()
    r.status_code = 200
    r.headers = {"content-type": "application/json"}
    r.json.return_value = payload
    r.raise_for_status = Mock()
    return r


class TestNearestFirst:
    def test_distance_to_each_geometry_type(self, plugin):
        d = plugin._point_to_esri_geometry_m
        lon, lat = -149.9, 61.2
        # 0.001 degree of latitude is about 111.4 m at 61 N.
        north = d(lon, lat, {"x": lon, "y": lat + 0.001})
        assert 111.0 < north < 111.8
        # 0.001 degree of longitude is about 53.8 m there.
        east = d(lon, lat, {"x": lon + 0.001, "y": lat})
        assert 53.4 < east < 54.2
        # A line passing 0.001 degree north, running east-west.
        line = {"paths": [[[lon - 0.01, lat + 0.001], [lon + 0.01, lat + 0.001]]]}
        assert abs(d(lon, lat, line) - north) < 0.5
        # The nearest point of a segment that ends short of the point.
        short = {"paths": [[[lon + 0.001, lat], [lon + 0.002, lat]]]}
        assert abs(d(lon, lat, short) - east) < 0.5
        square = {
            "rings": [
                [
                    [lon - 0.001, lat - 0.001],
                    [lon - 0.001, lat + 0.001],
                    [lon + 0.001, lat + 0.001],
                    [lon + 0.001, lat - 0.001],
                    [lon - 0.001, lat - 0.001],
                ]
            ]
        }
        assert d(lon, lat, square) == 0.0
        assert abs(d(lon + 0.002, lat, square) - east) < 0.5
        assert d(lon, lat, {"points": [[lon, lat + 0.002], [lon, lat + 0.001]]}) == north
        assert d(lon, lat, None) is None
        assert d(lon, lat, {"paths": []}) is None

    def _wire(self, plugin, features, count=None):
        plugin.get_dataset = AsyncMock(
            return_value={
                "id": ITEM,
                "type": "Feature Service",
                "url": LAYER_URL,
            }
        )
        plugin._get_meta_json = AsyncMock(
            return_value={"geometryType": "esriGeometryPoint"}
        )
        sent = []

        async def send(method, url, params=None, data=None, **kw):
            sent.append(params or data)
            if (params or data).get("returnCountOnly"):
                return _resp({"count": count})
            return _resp({"features": features})

        plugin._send = AsyncMock(side_effect=send)
        return sent

    @pytest.mark.asyncio
    async def test_rows_come_back_nearest_first_with_the_distance(
        self, plugin
    ):
        lon, lat = -149.9, 61.2
        features = [
            {"attributes": {"NAME": "far"},
             "geometry": {"x": lon, "y": lat + 0.003}},
            {"attributes": {"NAME": "near"},
             "geometry": {"x": lon, "y": lat + 0.0001}},
            {"attributes": {"NAME": "no shape"}, "geometry": None},
            {"attributes": {"NAME": "mid"},
             "geometry": {"x": lon, "y": lat + 0.001}},
        ]
        sent = self._wire(plugin, features)
        info = {}
        rows = await plugin.spatial_query_point(
            ITEM, lon, lat, limit=3, info=info, distance=500, units="feet"
        )
        assert [r["NAME"] for r in rows] == ["near", "mid", "far"]
        assert rows[0]["distance_feet"] == pytest.approx(36.6, abs=0.3)
        assert rows[2]["distance_feet"] == pytest.approx(1097, abs=3)
        # Every feature within the distance was read, not just `limit`.
        assert sent[0]["resultRecordCount"] == plugin.NEAR_FETCH_LIMIT
        assert sent[0]["returnGeometry"] == "true"
        assert info["total_count"] == 4
        assert info["distance_field"] == "distance_feet"
        assert "nearest_not_guaranteed" not in info

    @pytest.mark.asyncio
    async def test_more_than_were_read_is_said(self, plugin):
        lon, lat = -149.9, 61.2
        features = [
            {"attributes": {"NAME": str(i)},
             "geometry": {"x": lon, "y": lat + 0.0001 * i}}
            for i in range(plugin.NEAR_FETCH_LIMIT)
        ]
        self._wire(plugin, features, count=900)
        info = {}
        await plugin.spatial_query_point(
            ITEM, lon, lat, limit=5, info=info, distance=2, units="miles"
        )
        assert info["total_count"] == 900
        assert info["nearest_not_guaranteed"] is True

    @pytest.mark.asyncio
    async def test_without_a_distance_nothing_changes(self, plugin):
        plugin.get_dataset = AsyncMock(
            return_value={"id": ITEM, "type": "Feature Service", "url": LAYER_URL}
        )
        plugin._get_meta_json = AsyncMock(
            return_value={"geometryType": "esriGeometryPolygon"}
        )
        plugin._send = AsyncMock(
            return_value=_resp({"features": [{"attributes": {"A": 1}}]})
        )
        rows = await plugin.spatial_query_point(ITEM, -149.9, 61.2)
        assert rows == [{"A": 1}]
        params = plugin._send.await_args.kwargs["params"]
        assert params["returnGeometry"] == "false"
        assert params["resultRecordCount"] == 10


class TestLineAndPointFilters:
    LINE = {
        "type": "LineString",
        "coordinates": [[-149.886, 61.1267], [-149.886, 61.1249]],
    }

    def _wire(self, plugin):
        plugin.get_dataset = AsyncMock(
            return_value={"id": ITEM, "type": "Feature Service", "url": LAYER_URL}
        )
        plugin._send = AsyncMock(
            return_value=_resp({"features": [{"attributes": {"A": 1}}]})
        )

    @pytest.mark.asyncio
    async def test_a_line_with_a_distance_is_sent_as_a_polyline(self, plugin):
        self._wire(plugin)
        rows = await plugin.spatial_query_polygon(
            ITEM, filter_geometry=self.LINE, distance=50, units="feet"
        )
        assert rows == [{"A": 1}]
        sent = plugin._send.await_args.kwargs["data"]
        assert sent["geometryType"] == "esriGeometryPolyline"
        assert '"paths":[[[-149.886,61.1267],[-149.886,61.1249]]]' in sent["geometry"]
        assert sent["distance"] == "50.0"
        assert sent["units"] == "esriSRUnit_Foot"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "geometry,esri_type,needle",
        [
            ({"type": "Point", "coordinates": [-149.9, 61.2]},
             "esriGeometryPoint", '"x":-149.9'),
            ({"type": "MultiPoint",
              "coordinates": [[-149.9, 61.2], [-149.8, 61.1]]},
             "esriGeometryMultipoint", '"points":[['),
            ({"type": "MultiLineString",
              "coordinates": [[[-149.9, 61.2], [-149.8, 61.1]]]},
             "esriGeometryPolyline", '"paths":[[['),
            ({"type": "Feature", "geometry": LINE, "properties": {}},
             "esriGeometryPolyline", '"paths":[[['),
        ],
    )
    async def test_the_other_shapes(self, plugin, geometry, esri_type, needle):
        self._wire(plugin)
        await plugin.spatial_query_polygon(
            ITEM, filter_geometry=geometry, distance=10
        )
        sent = plugin._send.await_args.kwargs["data"]
        assert sent["geometryType"] == esri_type
        assert needle in sent["geometry"]

    @pytest.mark.asyncio
    async def test_a_line_without_a_distance_is_refused(self, plugin):
        self._wire(plugin)
        with pytest.raises(ToolInputError, match="pass distance"):
            await plugin.spatial_query_polygon(ITEM, filter_geometry=self.LINE)
        plugin._send.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "geometry,needle",
        [
            ({"type": "LineString", "coordinates": [[-149.9, 61.2]]},
             "at least two"),
            ({"type": "LineString",
              "coordinates": [[61.2, -149.9], [61.1, -149.8]]},
             "longitude first"),
            ({"type": "Point", "coordinates": []}, "position must be"),
            ({"type": "MultiPoint", "coordinates": []}, "no coordinates"),
            ({"type": "MultiLineString", "coordinates": [1, 2]}, "list of"),
            ({"type": "LineString", "coordinates": "abc"}, "list of"),
            ({"type": "MultiPoint", "coordinates": None}, "list of"),
        ],
    )
    async def test_bad_lines_and_points(self, plugin, geometry, needle):
        self._wire(plugin)
        with pytest.raises(ToolInputError, match=needle):
            await plugin.spatial_query_polygon(
                ITEM, filter_geometry=geometry, distance=10
            )

    @pytest.mark.asyncio
    async def test_a_polygon_is_sent_as_before(self, plugin):
        self._wire(plugin)
        square = {
            "type": "Polygon",
            "coordinates": [
                [[-149.9, 61.2], [-149.8, 61.2], [-149.8, 61.1],
                 [-149.9, 61.1], [-149.9, 61.2]]
            ],
        }
        await plugin.spatial_query_polygon(ITEM, filter_geometry=square)
        sent = plugin._send.await_args.kwargs["data"]
        assert sent["geometryType"] == "esriGeometryPolygon"
        assert "distance" not in sent


class TestLongWhere:
    def test_the_limit_is_six_thousand(self):
        clause = " OR ".join(f"NAME = 'Street {i}'" for i in range(200))
        assert 2000 < len(clause) < WhereValidator.MAX_LENGTH
        assert WhereValidator.validate(clause) == clause
        with pytest.raises(ValueError, match="max length"):
            WhereValidator.validate("A" * (WhereValidator.MAX_LENGTH + 1))

    @pytest.mark.asyncio
    async def test_a_long_query_get_goes_as_a_post(self, plugin):
        plugin.client = Mock()
        plugin.client.get = AsyncMock(return_value=_resp({}))
        plugin.client.post = AsyncMock(return_value=_resp({}))
        long_params = {"where": "X = 1 OR " * 300 + "X = 2", "f": "json"}
        await plugin._send("get", f"{LAYER_URL}/query", params=long_params)
        plugin.client.get.assert_not_awaited()
        assert plugin.client.post.await_args.kwargs["data"] == long_params

    @pytest.mark.asyncio
    async def test_short_gets_and_other_urls_are_left_alone(self, plugin):
        plugin.client = Mock()
        plugin.client.get = AsyncMock(return_value=_resp({}))
        plugin.client.post = AsyncMock(return_value=_resp({}))
        await plugin._send("get", f"{LAYER_URL}/query", params={"where": "1=1"})
        long_params = {"q": "x" * 4000}
        await plugin._send(
            "get", "https://example.maps.arcgis.com/sharing/rest/search",
            params=long_params,
        )
        assert plugin.client.get.await_count == 2
        plugin.client.post.assert_not_awaited()


class TestItemTitleInPlaceOfAnId:
    @pytest.mark.asyncio
    async def test_one_exact_title_is_used_and_said(self, plugin):
        hosted = _service("PropertyInformation_Hosted", "5" * 32)
        other = _service("PropertyInformation_Hosted_Old", "6" * 32)
        plugin._search_org_layers = AsyncMock(return_value=[other, hosted])
        args, caveats = await plugin._resolve_item_titles(
            {"item_id": "propertyinformation_hosted", "where": "1=1"}
        )
        assert args == {"item_id": "5" * 32, "where": "1=1"}
        (caveat,) = caveats
        assert caveat["code"] == "item_resolved_by_title"
        assert "5" * 32 in caveat["message"]
        clause = plugin._search_org_layers.await_args.kwargs["raw_clause"]
        assert clause == 'title:"propertyinformation_hosted"'

    @pytest.mark.asyncio
    async def test_no_exact_title_lists_the_close_ones(self, plugin):
        plugin._search_org_layers = AsyncMock(
            return_value=[_service("Streets_Hosted", "7" * 32)]
        )
        with pytest.raises(ToolInputError) as err:
            await plugin._resolve_item_titles({"filter_item_id": "Streets"})
        assert "`Streets_Hosted` = `" + "7" * 32 in str(err.value)
        assert "filter_item_id 'Streets' is not an item id" in str(err.value)

    @pytest.mark.asyncio
    async def test_no_title_at_all(self, plugin):
        plugin._search_org_layers = AsyncMock(return_value=[])
        with pytest.raises(ToolInputError, match="find_gis_content"):
            await plugin._resolve_item_titles({"item_id": "Nothing Like It"})

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "value",
        ["9" * 32, "abc123", "x", "https://example.com/a", 'a"b c', "", 7],
    )
    async def test_ids_and_non_titles_cost_no_search(self, plugin, value):
        plugin._search_org_layers = AsyncMock()
        args, caveats = await plugin._resolve_item_titles({"item_id": value})
        assert args == {"item_id": value} and caveats == []
        plugin._search_org_layers.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_lookup_leaves_the_ordinary_answer(self, plugin):
        plugin._search_org_layers = AsyncMock(
            side_effect=httpx.ConnectError("down")
        )
        args, caveats = await plugin._resolve_item_titles(
            {"item_id": "Streets_Hosted"}
        )
        assert args == {"item_id": "Streets_Hosted"} and caveats == []

    @pytest.mark.asyncio
    async def test_the_note_leads_the_answer(self, plugin):
        plugin._search_org_layers = AsyncMock(
            return_value=[_service("Zoning_Hosted", "8" * 32)]
        )
        plugin.get_dataset = AsyncMock(
            return_value={
                "id": "8" * 32, "title": "Zoning_Hosted",
                "type": "Feature Service", "url": LAYER_URL,
            }
        )
        result = await plugin.execute_tool(
            "get_item_details", {"item_id": "Zoning_Hosted"}
        )
        assert result.success, result.error_message
        assert result.content[0]["text"].startswith(
            "**NOTE:** item_id 'Zoning_Hosted' is a layer's title"
        )
        assert plugin.get_dataset.await_args.args == ("8" * 32,)


class TestBriefBanner:
    FULL = "FULL BANNER"
    BRIEF = "brief note"

    def _plugin(self, plugin):
        plugin._query_result_banner = lambda item_id: self.FULL
        plugin._query_result_banner_brief = lambda item_id: self.BRIEF
        return plugin

    @pytest.mark.parametrize(
        "summary,expected",
        [
            ({"returned": 1, "total_count": 1, "truncated": False}, "brief note"),
            ({"returned": 5, "total_count": None, "truncated": False}, "brief note"),
            ({"returned": 0, "total_count": 0, "truncated": False}, "brief note"),
            ({"returned": 6, "total_count": 6, "truncated": False}, "FULL BANNER"),
            # limit=1 to read a total: one row, 98,000 matches.
            ({"returned": 1, "total_count": 98000, "truncated": True}, "FULL BANNER"),
            ({"returned": 1, "total_count": None, "truncated": True}, "FULL BANNER"),
            ({"groups": 3}, "FULL BANNER"),
        ],
    )
    def test_which_banner(self, plugin, summary, expected):
        structured = {"summary": summary, "caveats": []}
        text = self._plugin(plugin)._apply_result_banner(
            ITEM, "rows", structured
        )
        assert text == f"{expected}\n\nrows"
        assert structured["caveats"][0] == {
            "code": "layer_notes", "message": expected,
        }

    def test_no_brief_text_means_the_full_banner(self, plugin):
        plugin._query_result_banner = lambda item_id: self.FULL
        text = plugin._apply_result_banner(
            ITEM, "rows", {"summary": {"returned": 1}, "caveats": []}
        )
        assert text.startswith(self.FULL)


class TestRelatedAndTitleWordLayers:
    def test_whole_topic_synonyms_and_tidy_swaps(self):
        class P(ExamplePlugin):
            TOPIC_SYNONYMS = {
                "right of way": ("easements",),
                "centerlines": ("streets",),
            }

        assert P._topic_alternatives("Right-of-Way") == ["easements"]
        assert P._topic_alternatives("street centerlines") == ["streets"]
        assert P._topic_alternatives("rail centerlines") == ["rail streets"]

    @pytest.mark.asyncio
    async def test_title_word_layers_follow_a_single_direct_hit(self, plugin):
        crash = _service("Crash_Network", "1" * 32)
        streets = _service("Streets_Hosted", "2" * 32)
        owners = _service("Street_Owners", "3" * 32)
        asked = []

        async def run_search(q, limit, sort_field="relevance"):
            asked.append(q)
            if "title:(street OR owners)" in q:
                return [crash, streets, owners]
            if "group:" in q:
                return []
            return [crash]

        plugin._run_search = AsyncMock(side_effect=run_search)
        text, structured = await plugin._find_gis_content(
            {"topic": "street owners"}
        )
        _valid(ExamplePlugin.ITEM_SEARCH_OUTPUT_SCHEMA, structured)
        assert [i["title"] for i in structured["items"]] == [
            "Crash_Network", "Streets_Hosted", "Street_Owners",
        ]
        assert structured["caveats"][0]["code"] == "title_word_layers"
        assert "Streets_Hosted, Street_Owners" in structured["caveats"][0]["message"]
        assert "> **ALSO LISTED:**" in text

    @pytest.mark.asyncio
    async def test_enough_direct_hits_cost_no_extra_search(self, plugin):
        hits = [_service(f"Storm_{i}", str(i) * 32) for i in (1, 2, 3)]
        plugin._run_search = AsyncMock(side_effect=[[], hits])
        _, structured = await plugin._find_gis_content({"topic": "storm drain"})
        assert plugin._run_search.await_count == 2
        assert len(structured["items"]) == 3

    @pytest.mark.asyncio
    async def test_a_single_word_costs_no_extra_search(self, plugin):
        plugin._run_search = AsyncMock(
            side_effect=[[], [_service("Zoning_Hosted", "1" * 32)]]
        )
        await plugin._find_gis_content({"topic": "zoning"})
        assert plugin._run_search.await_count == 2

    @pytest.mark.asyncio
    async def test_a_failed_extra_search_changes_nothing(self, plugin):
        crash = _service("Crash_Network", "1" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            if "title:(" in q:
                raise RuntimeError("portal down")
            return [] if "group:" in q else [crash]

        plugin._run_search = AsyncMock(side_effect=run_search)
        _, structured = await plugin._find_gis_content({"topic": "street owners"})
        assert [i["title"] for i in structured["items"]] == ["Crash_Network"]
        assert "title_word_layers" not in [
            c["code"] for c in structured["caveats"]
        ]


# ── Found reviewing 1.7.0 the same day ────────────────────────────────


class TestNearestFirstIsNotCalledASample:
    def _wire(self, plugin, n, count=None):
        lon, lat = -149.9, 61.2
        features = [
            {"attributes": {"NAME": str(i)},
             "geometry": {"x": lon, "y": lat + 0.0001 * (i + 1)}}
            for i in range(n)
        ]
        item = {"id": ITEM, "type": "Feature Service", "url": LAYER_URL}
        plugin.get_dataset = AsyncMock(return_value=item)
        plugin._get_meta_json = AsyncMock(
            return_value={"geometryType": "esriGeometryPoint", "fields": []}
        )

        async def send(method, url, params=None, data=None, **kw):
            if (params or data or {}).get("returnCountOnly"):
                return _resp({"count": count})
            return _resp({"features": features})

        plugin._send = AsyncMock(side_effect=send)
        plugin._layer_notes = AsyncMock(return_value=[])
        return {"item_id": ITEM, "lon": lon, "lat": lat,
                "distance": 500, "units": "feet"}

    @pytest.mark.asyncio
    async def test_the_nearest_one_of_thirty(self, plugin):
        args = self._wire(plugin, 30)
        result = await plugin.execute_tool(
            "spatial_query_point", {**args, "limit": 1}
        )
        assert result.success, result.error_message
        text = result.content[0]["text"]
        assert "returned the 1 NEAREST of the 30 features" in text
        assert "SAMPLE" not in text
        assert "repeat this call" not in text
        s = result.structured_content
        _valid(ExamplePlugin.QUERY_RESULT_OUTPUT_SCHEMA, s)
        assert s["summary"]["total_count"] == 30
        (cut,) = [c for c in s["caveats"] if c["code"] == "result_truncated"]
        assert "not a sample" in cut["message"]
        assert s["rows"][0]["NAME"] == "0"

    @pytest.mark.asyncio
    async def test_a_page_the_server_cut_says_what_was_measured(self, plugin):
        args = self._wire(plugin, plugin.NEAR_FETCH_LIMIT, count=900)
        result = await plugin.execute_tool(
            "spatial_query_point", {**args, "limit": 5}
        )
        text = result.content[0]["text"]
        assert f"than the {plugin.NEAR_FETCH_LIMIT} that were read" in text
        # Here the rows ARE a sample of the 900: the usual warning stays.
        assert "SAMPLE" in text

    def test_distance_across_the_antimeridian(self, plugin):
        d = plugin._point_to_esri_geometry_m
        across = d(179.999, 52.0, {"x": -179.999, "y": 52.0})
        assert 130 < across < 145


# ── Older accuracy findings from the same review ──────────────────────

import datetime  # noqa: E402


def _ms(*parts):
    return int(
        datetime.datetime(*parts, tzinfo=datetime.timezone.utc).timestamp()
        * 1000
    )


class TestDatetimeColumnsKeepMidnight:
    """2026-12-14 15:00 AKST is 2026-12-15T00:00:00Z. Printed as the
    bare date 2026-12-15 it read as the next day."""

    MIDNIGHT = _ms(2026, 12, 15)
    AFTERNOON = _ms(2026, 12, 14, 21, 30)

    def test_a_column_with_times_prints_midnight_as_a_moment(self, plugin):
        records = [{"EDITED": self.MIDNIGHT}, {"EDITED": self.AFTERNOON}]
        text, structured = plugin._format_query_results(
            records, 10, date_fields={"EDITED"}
        )
        assert [r["EDITED"] for r in structured["rows"]] == [
            "2026-12-15T00:00:00Z", "2026-12-14T21:30:00Z",
        ]
        assert "EDITED: 2026-12-15T00:00:00Z" in text

    def test_a_date_only_column_is_still_a_bare_date(self, plugin):
        records = [{"PUBDATE": self.MIDNIGHT}, {"PUBDATE": _ms(2026, 12, 6)},
                   {"PUBDATE": None}]
        _, structured = plugin._format_query_results(
            records, 10, date_fields={"PUBDATE"}
        )
        assert [r["PUBDATE"] for r in structured["rows"]] == [
            "2026-12-15", "2026-12-06", None,
        ]

    def test_each_column_is_judged_on_its_own(self, plugin):
        records = [{"PUBDATE": self.MIDNIGHT, "EDITED": self.MIDNIGHT},
                   {"PUBDATE": self.MIDNIGHT, "EDITED": self.AFTERNOON}]
        _, structured = plugin._format_query_results(
            records, 10, date_fields={"PUBDATE", "EDITED"}
        )
        assert structured["rows"][0] == {
            "PUBDATE": "2026-12-15", "EDITED": "2026-12-15T00:00:00Z",
        }

    def test_helpers(self, plugin):
        assert plugin._has_time_of_day([None, "", self.MIDNIGHT]) is False
        assert plugin._has_time_of_day([self.MIDNIGHT, self.AFTERNOON]) is True
        assert plugin._has_time_of_day(["x", True]) is False
        assert plugin._ms_to_iso_smart(self.MIDNIGHT) == "2026-12-15"
        assert (
            plugin._ms_to_iso_smart(self.MIDNIGHT, keep_time=True)
            == "2026-12-15T00:00:00Z"
        )


MERCATOR_META = {
    "extent": {
        # Anchorage in Web Mercator metres (about 61.2 N).
        "xmin": -16720000, "ymin": 8650000, "xmax": -16640000, "ymax": 8690000,
        "spatialReference": {"wkid": 102100, "latestWkid": 3857},
    }
}


class TestMercatorMeasureCaveat:
    def test_area_and_length_factors_at_anchorage(self, plugin):
        caveat = plugin._mercator_measure_caveat(
            ["NAME", "Shape__Area", "Shape__Length"], MERCATOR_META
        )
        assert caveat["code"] == "web_mercator_measure"
        message = caveat["message"]
        # sec^2(61.2) is about 4.3; sec(61.2) about 2.08.
        assert "`Shape__Area` is about 4.3" in message
        assert "`Shape__Length` is about 2.0" in message
        assert "Near latitude 61." in message

    @pytest.mark.parametrize(
        "fields,meta",
        [
            (["NAME", "Acres"], MERCATOR_META),
            (["Shape__Area"], {"extent": {"spatialReference": {"wkid": 4326},
                                           "ymin": 61, "ymax": 62}}),
            (["Shape__Area"], {"extent": {"spatialReference": {"wkid": 3338},
                                           "ymin": 1, "ymax": 2}}),
            (["Shape__Area"], {}),
            (["Shape__Area"], None),
            (None, MERCATOR_META),
        ],
    )
    def test_no_caveat_when_it_does_not_apply(self, plugin, fields, meta):
        assert plugin._mercator_measure_caveat(fields, meta) is None

    def test_other_spellings(self, plugin):
        for name in ("Shape_Area", "SHAPE.AREA", "Shape.STArea()"):
            assert plugin._mercator_measure_caveat([name], MERCATOR_META)
        for name in ("Shape_Length", "SHAPE.LEN", "Shape.STLength()"):
            assert plugin._mercator_measure_caveat([name], MERCATOR_META)
        assert plugin._mercator_measure_caveat(["Length_ft"], MERCATOR_META) is None


class TestLikeEscaping:
    def _wire(self, plugin):
        plugin._item_layer_url = AsyncMock(return_value=LAYER_URL)
        plugin._resolve_layer_url = AsyncMock(return_value=LAYER_URL)
        plugin._fetch_layer_meta = AsyncMock(
            return_value={"fields": [{"name": "ZONE", "type": "esriFieldTypeString"}]}
        )
        plugin._send = AsyncMock(
            return_value=_resp({"features": [{"attributes": {"ZONE": "R_2"}}]})
        )

    async def _where(self, plugin, like):
        self._wire(plugin)
        await plugin._get_distinct_values(
            {"item_id": ITEM, "field": "ZONE", "like": like}
        )
        call = plugin._send.await_args
        return (call.kwargs.get("params") or call.kwargs.get("data"))["where"]

    @pytest.mark.asyncio
    async def test_an_underscore_is_an_underscore(self, plugin):
        assert await self._where(plugin, "R_2") == "ZONE LIKE '%R!_2%' ESCAPE '!'"

    @pytest.mark.asyncio
    async def test_percent_and_the_escape_character_itself(self, plugin):
        assert (
            await self._where(plugin, "50%!")
            == "ZONE LIKE '%50!%!!%' ESCAPE '!'"
        )

    @pytest.mark.asyncio
    async def test_plain_text_is_sent_as_before(self, plugin):
        assert await self._where(plugin, "R-2") == "ZONE LIKE '%R-2%'"
        assert await self._where(plugin, "O'Malley") == "ZONE LIKE '%O''Malley%'"


class TestEllipsoidalBuffer:
    def test_metres_per_degree_at_anchorage(self, plugin):
        m_lat, m_lon = plugin._metres_per_degree(61.2)
        assert m_lat == pytest.approx(111433, abs=30)
        assert m_lon == pytest.approx(53780, abs=60)

    def test_half_a_mile_east_measures_half_a_mile(self, plugin):
        lat = 61.2
        _, m_lon = plugin._metres_per_degree(lat)
        half_mile = 804.672
        d_lon = half_mile / m_lon
        square = {
            "type": "Polygon",
            "coordinates": [[[-150.0, lat - 0.01], [-150.0, lat + 0.01],
                             [-149.99, lat + 0.01], [-149.99, lat - 0.01],
                             [-150.0, lat - 0.01]]],
        }
        got = plugin._point_to_geometry_distance_m(
            square, (-149.99 + d_lon, lat)
        )
        assert got == pytest.approx(half_mile, abs=0.05)
        # ...and agrees with the distance spatial_query_point reports.
        other = plugin._point_to_esri_geometry_m(
            -149.99 + d_lon, lat, {"x": -149.99, "y": lat}
        )
        assert other == pytest.approx(got, abs=0.05)
