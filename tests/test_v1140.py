"""1.14.0: speed findings from the 2026-12-21 review.

* A find_gis_content topic that matched nothing scanned the 20
  most-viewed services for a matching field by reading each service's
  root and then each layer in turn: 49 upstream calls, 2.9 s. One
  ``<service>/layers`` call returns every layer with its fields.
"""

from unittest.mock import AsyncMock

import pytest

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


def _layer(layer_id, name, *fields):
    return {
        "id": layer_id,
        "name": name,
        "fields": [{"name": f, "alias": f} for f in fields],
    }


class TestFieldScanReadsLayersInOneCall:
    @pytest.mark.asyncio
    async def test_one_call_per_service(self, plugin):
        streets = _service("Streets", "1" * 32)
        asked = []

        async def meta(url, validate=None):
            asked.append(url)
            assert url.endswith("/layers"), url
            return {
                "layers": [
                    _layer(0, "Streets", "SPEED_LIMIT", "NAME"),
                    _layer(1, "NotBuilt", "NAME"),
                ],
                "tables": [_layer(2, "Changes", "Old_Speed_Limit")],
            }

        plugin._search_org_layers = AsyncMock(return_value=[streets])
        plugin._get_meta_json = meta
        hits, inspected = await plugin._field_name_fallback("speed limit", 8)
        assert asked == [f"{SVC}/Streets/FeatureServer/layers"]
        assert inspected == 1
        (hit,) = hits
        assert [
            (f["name"], f["layer_index"], f["layer_name"])
            for f in hit["fields"]
        ] == [
            ("SPEED_LIMIT", 0, "Streets"),
            ("Old_Speed_Limit", 2, "Changes"),
        ]

    @pytest.mark.asyncio
    async def test_layers_per_service_cap_still_applies(self, plugin):
        plugin.FIELD_FALLBACK_LAYERS_PER_SERVICE = 2
        big = _service("Big", "2" * 32)

        async def meta(url, validate=None):
            return {
                "layers": [
                    _layer(i, f"L{i}", "SPEED_LIMIT") for i in range(5)
                ]
            }

        plugin._search_org_layers = AsyncMock(return_value=[big])
        plugin._get_meta_json = meta
        hits, _ = await plugin._field_name_fallback("speed limit", 8)
        assert [f["layer_index"] for f in hits[0]["fields"]] == [0, 1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "layers_answer",
        [
            RuntimeError("Invalid URL"),
            {"layers": [{"id": 0, "name": "Streets"}]},
            {},
        ],
    )
    async def test_a_server_without_layers_falls_back(
        self, plugin, layers_answer
    ):
        streets = _service("Streets", "1" * 32)
        asked = []

        async def meta(url, validate=None):
            asked.append(url.rsplit("/FeatureServer", 1)[1])
            if url.endswith("/layers"):
                if isinstance(layers_answer, Exception):
                    raise layers_answer
                return layers_answer
            if url.endswith("/0"):
                return _layer(0, "Streets", "SPEED_LIMIT")
            return {"layers": [{"id": 0, "name": "Streets"}]}

        plugin._search_org_layers = AsyncMock(return_value=[streets])
        plugin._get_meta_json = meta
        hits, _ = await plugin._field_name_fallback("speed limit", 8)
        assert asked == ["/layers", "", "/0"]
        assert hits[0]["fields"][0]["name"] == "SPEED_LIMIT"

    @pytest.mark.asyncio
    async def test_an_item_that_is_one_layer_is_read_directly(self, plugin):
        item = _service("One", "3" * 32)
        item["url"] += "/3"
        asked = []

        async def meta(url, validate=None):
            asked.append(url)
            return _layer(3, "One", "SPEED_LIMIT")

        plugin._search_org_layers = AsyncMock(return_value=[item])
        plugin._get_meta_json = meta
        hits, _ = await plugin._field_name_fallback("speed limit", 8)
        assert asked == [f"{SVC}/One/FeatureServer/3"]
        assert hits[0]["fields"][0]["layer_index"] == 3
