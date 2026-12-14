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
