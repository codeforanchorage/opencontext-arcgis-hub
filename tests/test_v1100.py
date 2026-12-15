"""v1.10.0: tools/list sends a shorter form of each output schema.

Every client downloads every tool's schemas at the start of every
session. Output schemas were more than half of that, and most of those
bytes were the same `caveats` item schema on every tool, an echo of the
arguments (`query`), and `"minimum": 0`. The advertised form drops
those; the full schemas stay as what results are tested against.
"""

import copy
import json

import pytest
from jsonschema import Draft202012Validator

from tests.profile import ExampleConfig, ExamplePlugin


@pytest.fixture
def plugin():
    cfg = {
        "portal_base_url": "https://example.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "abc123",
        "org_id": "org123",
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.com/gallery",
        "timeout": 20,
    }
    p = ExamplePlugin(cfg)
    p.plugin_config = ExampleConfig(**cfg)
    return p


def _size(obj):
    return len(json.dumps(obj, separators=(",", ":")).encode("utf-8"))


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


class TestTheAdvertisedSchemaIsShorterAndLooser:
    def test_every_tool_is_listed_with_the_short_form(self, plugin):
        for tool in plugin.get_tools():
            full = plugin.TOOL_OUTPUT_SCHEMAS[tool.name]
            assert tool.output_schema == plugin._advertised_output_schema(full)
            assert _size(tool.output_schema) < _size(full), tool.name

    def test_the_shape_a_client_relies_on_is_kept(self, plugin):
        for name, full in plugin.TOOL_OUTPUT_SCHEMAS.items():
            short = plugin._advertised_output_schema(full)
            assert short["type"] == full["type"], name
            assert short.get("required") == full.get("required"), name
            assert short.get("additionalProperties") == full.get(
                "additionalProperties"
            ), name
            assert set(short["properties"]) == set(full["properties"]), name
            # Everything but the two echoes keeps its own definition,
            # descriptions included.
            for key, sub in full["properties"].items():
                if key in ("caveats", "query"):
                    continue
                stripped = copy.deepcopy(sub)
                for node in _walk(stripped):
                    if node.get("minimum") == 0 and "type" in node:
                        del node["minimum"]
                assert short["properties"][key] == stripped, (name, key)

    def test_caveats_and_query_are_sent_in_short_form(self, plugin):
        short = plugin._advertised_output_schema(
            plugin.QUERY_RESULT_OUTPUT_SCHEMA
        )
        assert short["properties"]["query"] == {"type": "object"}
        caveats = short["properties"]["caveats"]
        assert caveats["items"]["required"] == ["code", "message"]
        assert set(caveats["items"]["properties"]) == {"code", "message"}

    def test_a_caveat_with_extra_keys_still_conforms(self, plugin):
        short = plugin._advertised_output_schema(
            plugin.QUERY_RESULT_OUTPUT_SCHEMA
        )
        instance = {
            "query": {"item_id": "a" * 32, "container": {"where": "1=1"}},
            "summary": {"returned": 0, "total_count": 0, "truncated": False},
            "rows": [],
            "caveats": [
                {
                    "code": "limit_reached",
                    "message": "cut",
                    "limit": 1000,
                    "count": 3,
                    "candidates": [{"id": 1}],
                }
            ],
        }
        assert not list(Draft202012Validator(short).iter_errors(instance))
        # ... and a caveat without a code is still refused.
        instance["caveats"] = [{"message": "cut"}]
        assert list(Draft202012Validator(short).iter_errors(instance))

    def test_the_full_schemas_are_not_changed_by_listing(self, plugin):
        before = copy.deepcopy(plugin.TOOL_OUTPUT_SCHEMAS)
        first = plugin.get_tools()
        second = plugin.get_tools()
        assert plugin.TOOL_OUTPUT_SCHEMAS == before
        # Each listing gets its own copy: a caller editing one tool's
        # schema must not edit another's, or the next listing's.
        first[0].output_schema["properties"]["caveats"]["x"] = 1
        assert "x" not in second[0].output_schema["properties"]["caveats"]
        assert "x" not in plugin._CAVEATS_ADVERTISED

    def test_no_schema_is_left_alone(self, plugin):
        assert plugin._advertised_output_schema(None) is None

    def test_the_listing_stays_under_its_budget(self, plugin):
        # 15 tools were about 69 KB before this change and are 54 KB
        # now. A budget, so that
        # the listing does not grow back unnoticed: raise it on
        # purpose, with the reason, when a tool is added.
        listing = [
            {
                "name": t.name,
                "description": t.description,
                "inputSchema": t.input_schema,
                "outputSchema": t.output_schema,
            }
            for t in plugin.get_tools()
        ]
        assert _size(listing) < 56_000
