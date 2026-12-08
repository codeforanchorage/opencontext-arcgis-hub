"""One layer index per item on the tools that work on two layers.

They read layer 0 of each service and nothing could point them
elsewhere: school attendance areas (layers 1-3 of a schools service
whose layer 0 is the school points) could not be aggregated into,
filtered by or spanned at all.
"""

from unittest.mock import AsyncMock

import pytest

from core.interfaces import ToolInputError
from tests import test_layer_choice_and_reload as base
from tests.profile import ExamplePlugin
from tests.test_edge_tolerance_review import IdsUpstream, _container
from tests.test_layer_choice_and_reload import (
    ITEM,
    ROOT,
    Upstream,
    _codes,
    _layer,
)

plugin = base.plugin
OTHER = "f" * 32


class _Stop(Exception):
    pass


def _resolved(plugin):
    """Record _resolve_layer_url calls and stop the tool at the first."""
    plugin._resolve_layer_url = AsyncMock(side_effect=_Stop())
    return plugin._resolve_layer_url


class TestTheArgumentsExist:
    def test_every_two_layer_tool_declares_an_index_per_item(self, plugin):
        tools = {t.name: t for t in plugin.get_tools()}
        for name, pairs in ExamplePlugin.ITEM_LAYER_INDEX_ARGS.items():
            props = tools[name].input_schema["properties"]
            for index_arg, item_arg in pairs:
                assert item_arg in props, (name, item_arg)
                assert props[index_arg]["type"] == "integer"
                assert props[index_arg]["minimum"] == 0
                assert item_arg in props[index_arg]["description"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", [-1, "two"])
    async def test_a_bad_index_is_refused(self, plugin, bad):
        plugin._send = Upstream()
        result = await plugin.execute_tool(
            "filter_by_polygon",
            {
                "source_item_id": ITEM,
                "container_item_id": OTHER,
                "container_where": "NAME='x'",
                "container_layer_index": bad,
            },
        )
        assert not result.success
        assert "container_layer_index" in result.error_message


class TestResolver:
    @pytest.mark.asyncio
    async def test_an_index_selects_that_layer_of_the_service(self, plugin):
        plugin._send = Upstream()
        assert await plugin._resolve_layer_url(ITEM) == f"{ROOT}/0"
        assert await plugin._resolve_layer_url(ITEM, 2) == f"{ROOT}/2"

    @pytest.mark.asyncio
    async def test_a_layer_the_service_lacks_is_refused(self, plugin):
        plugin._send = Upstream()
        with pytest.raises(ToolInputError) as e:
            await plugin._resolve_layer_url(ITEM, 9)
        assert "layer_index 9 does not exist" in str(e.value)
        assert "1 (Elementary Areas)" in str(e.value)


class TestEachToolPassesItsIndexes:
    @pytest.mark.asyncio
    async def test_aggregate(self, plugin):
        calls = _resolved(plugin)
        with pytest.raises(_Stop):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": ITEM,
                    "aggregation_item_id": OTHER,
                    "group_by_field": "NAME",
                    "aggregation_layer_index": 1,
                }
            )
        assert calls.await_args.args == (OTHER, 1)

    @pytest.mark.asyncio
    async def test_aggregate_source(self, plugin):
        plugin._fetch_aggregation_polygons = AsyncMock(
            return_value=[{"group": "A", "geometry": None}]
        )
        calls = _resolved(plugin)
        with pytest.raises(_Stop):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": ITEM,
                    "aggregation_item_id": OTHER,
                    "group_by_field": "NAME",
                    "source_layer_index": 3,
                }
            )
        # No aggregation index given: the old three-argument call.
        assert plugin._fetch_aggregation_polygons.await_args.args == (
            OTHER, "NAME", "1=1",
        )
        assert calls.await_args.args == (ITEM, 3)

    @pytest.mark.asyncio
    async def test_no_index_resolves_exactly_as_before(self, plugin):
        calls = _resolved(plugin)
        with pytest.raises(_Stop):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": ITEM,
                    "aggregation_item_id": OTHER,
                    "group_by_field": "NAME",
                }
            )
        assert calls.await_args.args == (OTHER,)

    @pytest.mark.asyncio
    async def test_aggregation_sets_of_two_layers_are_cached_apart(
        self, plugin
    ):
        seen = []

        async def fetch(layer_url, **kw):
            seen.append(layer_url)
            return [
                {"geometry": {"type": "Polygon", "coordinates": []},
                 "properties": {"NAME": layer_url[-1]}}
            ]

        plugin._send = Upstream()
        plugin._paged_geojson_fetch = fetch
        one = await plugin._fetch_aggregation_polygons(ITEM, "NAME", "1=1", 1)
        two = await plugin._fetch_aggregation_polygons(ITEM, "NAME", "1=1", 2)
        again = await plugin._fetch_aggregation_polygons(ITEM, "NAME", "1=1", 1)
        assert seen == [f"{ROOT}/1", f"{ROOT}/2"]
        assert one == again and one != two

    @pytest.mark.asyncio
    async def test_coverage(self, plugin):
        plugin._resolve_layer_url = AsyncMock(
            side_effect=[f"{ROOT}/2", _Stop()]
        )
        with pytest.raises(_Stop):
            await plugin._coverage_by_polygon(
                {
                    "target_item_id": ITEM,
                    "overlay_item_id": OTHER,
                    "target_id_field": "NAME",
                    "target_layer_index": 2,
                    "overlay_layer_index": 1,
                }
            )
        first, second = plugin._resolve_layer_url.await_args_list
        assert first.args == (ITEM, 2)
        assert second.args == (OTHER, 1)

    @pytest.mark.asyncio
    async def test_spanning(self, plugin):
        plugin._resolve_layer_url = AsyncMock(
            side_effect=[f"{ROOT}/0", _Stop()]
        )
        with pytest.raises(_Stop):
            await plugin._find_features_spanning_classifications(
                {
                    "source_item_id": ITEM,
                    "classification_item_id": OTHER,
                    "classification_field": "NAME",
                    "classification_layer_index": 2,
                }
            )
        first, second = plugin._resolve_layer_url.await_args_list
        assert first.args == (ITEM,)
        assert second.args == (OTHER, 2)

    @pytest.mark.asyncio
    async def test_spanning_two_layers_of_one_service(self, plugin):
        """School points against the attendance areas beside them is
        not a layer against itself."""
        _resolved(plugin)
        args = {
            "source_item_id": ITEM,
            "classification_item_id": ITEM,
            "classification_field": "NAME",
        }
        with pytest.raises(ToolInputError) as e:
            await plugin._find_features_spanning_classifications(dict(args))
        assert "same layer" in str(e.value)
        with pytest.raises(ToolInputError):
            await plugin._find_features_spanning_classifications(
                {**args, "source_layer_index": 0}
            )
        with pytest.raises(_Stop):
            await plugin._find_features_spanning_classifications(
                {**args, "classification_layer_index": 1}
            )

    @pytest.mark.asyncio
    async def test_filter_by_polygon(self, plugin):
        _container(plugin)
        up = IdsUpstream(reaching=[4], inside=[])
        plugin._send = up
        result = await plugin.execute_tool(
            "filter_by_polygon",
            {
                "source_item_id": ITEM,
                "container_item_id": OTHER,
                "container_where": "NAME='x'",
                "source_layer_index": 2,
                "container_layer_index": 1,
            },
        )
        assert result.success, result.error_message
        # The container is counted and fetched on its layer...
        assert plugin._fetch_filter_polygon.await_args.args == (
            OTHER, "NAME='x'", 1,
        )
        counted = [
            u for u, p in up.calls if p.get("returnCountOnly") == "true"
        ]
        assert counted and all(u == f"{ROOT}/1/query" for u in counted)
        # ...and the source is queried on its own.
        source = [
            u for u, p in up.calls
            if p.get("returnIdsOnly") or p.get("objectIds")
        ]
        assert source and all(u == f"{ROOT}/2/query" for u in source)
        assert "other_layers" not in _codes(result)

    @pytest.mark.asyncio
    async def test_spatial_query_polygon_filter_layer(self, plugin):
        _container(plugin)
        plugin._send = Upstream()
        result = await plugin.execute_tool(
            "spatial_query_polygon",
            {"item_id": ITEM, "filter_item_id": OTHER, "filter_layer_index": 3},
        )
        assert result.success, result.error_message
        assert plugin._fetch_filter_polygon.await_args.args == (OTHER, "1=1", 3)

    @pytest.mark.asyncio
    async def test_fetch_filter_polygon_reads_the_layer(self, plugin):
        up = Upstream(count=None)
        plugin._send = up
        with pytest.raises(Exception):
            await plugin._fetch_filter_polygon(OTHER, "1=1", 2)
        assert any(u == f"{ROOT}/2/query" for u in up.queried())
        with pytest.raises(ToolInputError) as e:
            await plugin._fetch_filter_polygon(OTHER, "1=1", 9)
        assert "layer_index 9 does not exist" in str(e.value)


class TestTheCallerIsToldWhichLayerWasUsed:
    @pytest.mark.asyncio
    async def test_default_layers_of_a_multi_layer_service_say_so(
        self, plugin
    ):
        _container(plugin)
        plugin._send = IdsUpstream(reaching=[4], inside=[])
        result = await plugin.execute_tool(
            "filter_by_polygon",
            {
                "source_item_id": ITEM,
                "container_item_id": OTHER,
                "container_where": "NAME='x'",
            },
        )
        assert result.success, result.error_message
        notes = [
            c["message"]
            for c in result.structured_content["caveats"]
            if c["code"] == "other_layers"
        ]
        assert len(notes) == 2
        assert "source_item_id" in notes[0]
        assert "source_layer_index=<n>" in notes[0]
        assert "container_layer_index=<n>" in notes[1]
        assert "layer 0 (Schools) ONLY was used" in notes[1]
        assert "1 (Elementary Areas)" in notes[1]

    @pytest.mark.asyncio
    async def test_a_point_layer_where_polygons_are_needed_names_the_way_out(
        self, plugin
    ):
        """Layer 0 of the schools service is the school points; the
        error used to end at 'must point at a polygon layer'."""
        plugin._send = Upstream(layer=_layer("esriGeometryPoint"))
        result = await plugin.execute_tool(
            "aggregate_by_polygon",
            {
                "source_item_id": OTHER,
                "aggregation_item_id": ITEM,
                "group_by_field": "NAME",
            },
        )
        assert not result.success
        msg = result.error_message
        assert "must point at a polygon layer" in msg
        assert "1 (Elementary Areas, Polygon)" in msg
        assert "aggregation_layer_index=<n>" in msg
