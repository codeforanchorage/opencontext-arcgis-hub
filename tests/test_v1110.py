"""Findings from the 2026-12-16 review of two days of Anchorage GIS logs.

* query_data with ``UNIT_ID IS NULL`` on the address points answered
  "No records" twice: the layer stores a blank unit as '' (431 NULLs
  against ~100,000 blanks), which IS NULL does not match.
* search_spatial_layers had none of find_gis_content's extra layers:
  "street centerlines" listed only a planning boundary, twice, where
  find_gis_content also lists the street layers.
* spatial_query_point said "this layer's extent covers ~42% of
  Anchorage" about Park_Land on a midtown search that had found eight
  parks, and said nothing when a point outside a layer found nothing.
"""

import json
from unittest.mock import AsyncMock, Mock

import pytest
from jsonschema import Draft202012Validator

from tests.profile import ExampleConfig, ExamplePlugin

ORG = "org123"
ITEM = "a" * 32
LAYER_URL = (
    f"https://services2.arcgis.com/{ORG}/arcgis/rest/services/"
    "Addresses/FeatureServer/0"
)


@pytest.fixture
def plugin():
    config = {
        "portal_base_url": "https://example.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "abc123",
        "org_id": ORG,
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.com/gallery",
        "timeout": 30,
    }
    p = ExamplePlugin(config)
    p.plugin_config = ExampleConfig(**config)
    p.ARCGIS_RETRY_BACKOFF_S = 0
    p.get_dataset = AsyncMock(
        return_value={"id": ITEM, "type": "Feature Service", "url": LAYER_URL}
    )
    p._layer_notes = AsyncMock(return_value=[])
    return p


def _resp(payload):
    r = Mock()
    r.status_code = 200
    r.text = json.dumps(payload)
    r.json.return_value = payload
    r.headers = {"content-type": "application/json"}
    return r


def _valid(schema, instance):
    errors = list(Draft202012Validator(schema).iter_errors(instance))
    assert not errors, [e.message for e in errors]


def _codes(structured):
    return [c["code"] for c in structured["caveats"]]


# ── IS NULL against blank text ────────────────────────────────────────

ADDRESS_LAYER = {
    "geometryType": "esriGeometryPoint",
    "objectIdField": "OBJECTID",
    "fields": [
        {"name": "OBJECTID", "type": "esriFieldTypeOID"},
        {"name": "STREET_NAME", "type": "esriFieldTypeString"},
        {"name": "UNIT_ID", "type": "esriFieldTypeString"},
        {"name": "HOUSE_NUMBER", "type": "esriFieldTypeInteger"},
    ],
}


class AddressUpstream:
    """Rows have UNIT_ID '' (never NULL); counts follow the WHERE."""

    def __init__(self, blank=12):
        self.blank = blank
        self.counts = []

    async def __call__(self, method, url, params=None, data=None, **kw):
        sent = dict(params or data or {})
        if not url.endswith("/query"):
            return _resp(ADDRESS_LAYER)
        where = sent.get("where", "")
        if sent.get("returnCountOnly") == "true":
            self.counts.append(where)
            return _resp({"count": self.blank if "= ''" in where else 0})
        return _resp({"features": []})


class TestBlankIsNotNull:
    async def _query(self, plugin, where, blank=12):
        up = AddressUpstream(blank)
        plugin._send = AsyncMock(side_effect=up.__call__)
        result = await plugin.execute_tool(
            "query_data", {"item_id": ITEM, "where": where}
        )
        assert result.success, result.error_message
        return result, up

    @pytest.mark.asyncio
    async def test_blank_rows_missed_by_is_null_are_counted(self, plugin):
        result, up = await self._query(
            plugin, "STREET_NAME = 'BUNN' AND UNIT_ID IS NULL"
        )
        s = result.structured_content
        _valid(ExamplePlugin.QUERY_RESULT_OUTPUT_SCHEMA, s)
        (caveat,) = [c for c in s["caveats"] if c["code"] == "blank_not_null"]
        assert caveat["count"] == 12
        assert "(UNIT_ID IS NULL OR UNIT_ID = '')" in caveat["message"]
        assert "STREET_NAME = 'BUNN' AND UNIT_ID = ''" in up.counts
        assert "store UNIT_ID as ''" in result.content[0]["text"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "where",
        [
            "UNIT_ID IS NOT NULL",
            "(UNIT_ID IS NULL OR UNIT_ID = '')",
            "HOUSE_NUMBER IS NULL",  # not a text field
            "NOT (UNIT_ID IS NULL)",
            "STREET_NAME = 'UNIT_ID IS NULL'",
        ],
    )
    async def test_nothing_to_say(self, plugin, where):
        result, up = await self._query(plugin, where)
        assert "blank_not_null" not in _codes(result.structured_content)

    @pytest.mark.asyncio
    async def test_no_blank_rows_no_caveat(self, plugin):
        result, _ = await self._query(plugin, "UNIT_ID IS NULL", blank=0)
        assert "blank_not_null" not in _codes(result.structured_content)


# ── search_spatial_layers lists related-term layers ──────────────────


def _service(name, item_id):
    return {
        "id": item_id,
        "title": name,
        "type": "Feature Service",
        "url": f"https://services2.arcgis.com/{ORG}/arcgis/rest/services/"
        f"{name}/FeatureServer",
    }


class Synonyms(ExamplePlugin):
    TOPIC_SYNONYMS = {
        **ExamplePlugin.TOPIC_SYNONYMS,
        "centerlines": ("streets",),
        "centerline": ("streets",),
    }


@pytest.fixture
def synonym_plugin(plugin):
    p = Synonyms(dict(plugin.config))
    p.plugin_config = plugin.plugin_config
    return p


class TestSearchSpatialLayersRelatedTerms:
    @pytest.mark.asyncio
    async def test_street_centerlines_lists_the_street_layers(
        self, synonym_plugin
    ):
        amats = _service("MOA_AMATS_Boundary", "1" * 32)
        streets = _service("Streets_Hosted", "2" * 32)
        asked = []

        async def run_search(q, limit, sort_field="relevance"):
            asked.append(q)
            if "(streets)" in q:
                return [streets]
            if "title:(" in q:
                return []
            return [amats]

        synonym_plugin._run_search = AsyncMock(side_effect=run_search)
        result = await synonym_plugin.execute_tool(
            "search_spatial_layers",
            {"query": "street centerlines", "layer_type": "layers"},
        )
        assert result.success, result.error_message
        s = result.structured_content
        _valid(ExamplePlugin.ITEM_SEARCH_OUTPUT_SCHEMA, s)
        assert [i["title"] for i in s["items"]] == [
            "MOA_AMATS_Boundary",
            "Streets_Hosted",
        ]
        assert "related_term_layers" in _codes(s)
        assert "ALSO LISTED" in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_data_only_search_is_unchanged(self, synonym_plugin):
        synonym_plugin._run_search = AsyncMock(return_value=[])
        await synonym_plugin.execute_tool(
            "search_spatial_layers",
            {"query": "street centerlines", "layer_type": "data"},
        )
        assert synonym_plugin._run_search.await_count == 1

    @pytest.mark.asyncio
    async def test_enough_hits_and_no_synonym_cost_nothing(self, plugin):
        hits = [_service(f"Park_{i}", str(i) * 32) for i in (1, 2, 3)]
        plugin._run_search = AsyncMock(return_value=hits)
        result = await plugin.execute_tool(
            "search_spatial_layers", {"query": "parks"}
        )
        assert plugin._run_search.await_count == 1
        assert len(result.structured_content["items"]) == 3


# ── coverage on a point query ─────────────────────────────────────────


class Region(ExamplePlugin):
    @classmethod
    def _region_coverage_pct(cls, extent):
        return 0.42


@pytest.fixture
def region_plugin(plugin):
    p = Region(dict(plugin.config))
    p.plugin_config = plugin.plugin_config
    p.ARCGIS_RETRY_BACKOFF_S = 0
    p.get_dataset = plugin.get_dataset
    p._layer_notes = plugin._layer_notes
    return p


PARK_EXTENT = {  # roughly midtown Anchorage, Web Mercator
    "xmin": -16696000.0,
    "ymin": 8665000.0,
    "xmax": -16677000.0,
    "ymax": 8682000.0,
    "spatialReference": {"wkid": 102100, "latestWkid": 3857},
}


def _point_send(features):
    layer = {
        "geometryType": "esriGeometryPolygon",
        "fields": [{"name": "Name", "type": "esriFieldTypeString"}],
        "extent": PARK_EXTENT,
    }

    async def send(method, url, params=None, data=None, **kw):
        if url.endswith("/query"):
            return _resp({"features": features})
        return _resp(layer)

    return send


class TestCoverageOnPointQueries:
    def test_point_in_extent(self):
        inside = ExamplePlugin._point_in_extent
        assert inside(-149.8993, 61.2040, PARK_EXTENT) is True
        assert inside(-149.1, 61.6, PARK_EXTENT) is False
        geo = {
            "xmin": -150, "ymin": 61, "xmax": -149, "ymax": 62,
            "spatialReference": {"wkid": 4326},
        }
        assert inside(-149.5, 61.5, geo) is True
        assert inside(-148.5, 61.5, geo) is False
        assert inside(-149.5, 61.5, {**geo, "spatialReference": {"wkid": 26934}}) is None
        assert inside(-149.5, 61.5, None) is None

    @pytest.mark.asyncio
    async def test_found_features_carry_no_region_coverage_note(
        self, region_plugin
    ):
        region_plugin._send = AsyncMock(
            side_effect=_point_send([{"attributes": {"Name": "Chester"}}])
        )
        result = await region_plugin.execute_tool(
            "spatial_query_point",
            {"item_id": ITEM, "lon": -149.8993, "lat": 61.2040},
        )
        assert result.success, result.error_message
        assert "limited_coverage" not in _codes(result.structured_content)
        assert "LIMITED COVERAGE" not in result.content[0]["text"]

    @pytest.mark.asyncio
    async def test_nothing_found_outside_the_layer_says_so(
        self, region_plugin
    ):
        region_plugin._send = AsyncMock(side_effect=_point_send([]))
        result = await region_plugin.execute_tool(
            "spatial_query_point",
            {"item_id": ITEM, "lon": -149.1, "lat": 61.6},
        )
        s = result.structured_content
        _valid(ExamplePlugin.QUERY_RESULT_OUTPUT_SCHEMA, s)
        assert "outside_coverage" in _codes(s)
        assert result.content[0]["text"].startswith("**NOTE:** The point")

    @pytest.mark.asyncio
    async def test_nothing_found_inside_the_layer_is_plain(
        self, region_plugin
    ):
        region_plugin._send = AsyncMock(side_effect=_point_send([]))
        result = await region_plugin.execute_tool(
            "spatial_query_point",
            {"item_id": ITEM, "lon": -149.8993, "lat": 61.2040},
        )
        assert "outside_coverage" not in _codes(result.structured_content)
