"""Three findings from the 2026-12-07 review of the 8 m boundary rule
and the reload caveat.

- Shrinking a multi-part area deleted any part narrower than 16 m: a
  50-ft lot zoned on its own could match nothing. (Such a part is kept,
  shrunk by 2 m: kept at full outline, as first released, it matched
  every neighbour sharing its edge.)
- filter_by_polygon tested the shrunk area only, so a small feature
  wholly inside the area but near its edge (a garage in the corner of a
  lot) was left out, with no caveat when that emptied the result.
- The reload caveat re-read stale layer metadata only after an EMPTY
  result; a half-loaded layer answers with a low count as readily.
"""

import json
import math
from unittest.mock import AsyncMock

import pytest

from tests.profile import ExamplePlugin
from tests import test_layer_choice_and_reload as base
from tests.test_layer_choice_and_reload import (
    ITEM,
    ROOT,
    Upstream,
    _codes,
    _layer,
    _resp,
    _text,
)

# The same plugin fixture, shared by name rather than imported (an
# imported fixture reads as redefined by every test that takes it).
plugin = base.plugin

LAT = 61.2
KX = 111320.0 * math.cos(math.radians(LAT))
KY = 110574.0


def _ring(points_m):
    return [[-149.9 + x / KX, LAT + y / KY] for x, y in points_m]


def _rect(x, y, w, h):
    return _ring([(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)])


def _area_m2(ring):
    total = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        total += (x1 * KX) * (y2 * KY) - (x2 * KX) * (y1 * KY)
    return abs(total) / 2.0


def _areas(rings):
    return sorted(round(_area_m2(r)) for r in rings)


class TestNarrowPartsSurviveTheInset:
    def test_a_plain_area_is_only_shrunk(self):
        out = ExamplePlugin._inset_esri_rings([_rect(0, 0, 100, 100)], 8.0)
        assert _areas(out) == pytest.approx([84 * 84], abs=10)

    def test_a_narrow_separate_part_is_kept(self):
        out = ExamplePlugin._inset_esri_rings(
            [_rect(0, 0, 100, 100), _rect(200, 0, 15.24, 42)], 8.0
        )
        small, big = _areas(out)
        assert big == pytest.approx(84 * 84, abs=10)
        # Kept, shrunk by the small EDGE_TOLERANCE_NARROW_M (2 m) so a
        # neighbour sharing its edge is not in it.
        assert small == pytest.approx(11.24 * 38, abs=5)

    def test_a_narrow_neck_is_kept(self):
        flag = _ring(
            [(0, 0), (100, 0), (100, 100), (56, 100), (56, 160),
             (44, 160), (44, 100), (0, 100), (0, 0)]
        )
        out = ExamplePlugin._inset_esri_rings([flag], 8.0)
        small, big = _areas(out)
        assert big == pytest.approx(84 * 84, abs=10)
        assert small == pytest.approx(8 * 55.75, abs=15)

    def test_a_kept_narrow_piece_does_not_reach_its_own_edge(self):
        """At full outline a narrow piece matched every neighbour that
        shared its edge: of 15 Anchorage parcels this added as
        "split-zoned", 14 touched the second zone along an edge only."""
        out = ExamplePlugin._inset_esri_rings(
            [_rect(0, 0, 100, 100), _rect(200, 0, 15.24, 42)], 8.0
        )
        piece = min(out, key=_area_m2)
        xs = [(p[0] + 149.9) * KX for p in piece]
        assert min(xs) == pytest.approx(202.0, abs=0.3)
        assert max(xs) == pytest.approx(213.24, abs=0.3)

    def test_rounded_corners_are_not_kept_as_parts(self):
        # An L: its inner corner and outer corners lose a little to the
        # shrink; none of that is a "narrow part".
        ell = _ring(
            [(0, 0), (100, 0), (100, 40), (40, 40), (40, 100), (0, 100),
             (0, 0)]
        )
        assert len(ExamplePlugin._inset_esri_rings([ell], 8.0)) == 1

    def test_an_area_too_narrow_everywhere_is_still_none(self):
        assert (
            ExamplePlugin._inset_esri_rings([_rect(0, 0, 15, 42)], 8.0)
            is None
        )


class IdsUpstream(Upstream):
    """Answers returnIdsOnly per spatial relation, and attribute
    fetches by objectIds."""

    def __init__(self, reaching, inside, ids_error=False, **kw):
        super().__init__(**kw)
        self.reaching, self.inside, self.ids_error = (
            reaching, inside, ids_error
        )

    async def __call__(self, method, url, params=None, data=None, **kw):
        sent = dict(params or data or {})
        if url.endswith("/query") and sent.get("returnIdsOnly") == "true":
            self.calls.append((url, sent))
            if self.ids_error:
                return _resp({"error": {"code": 400, "message": "no"}})
            ids = (
                self.inside
                if sent["spatialRel"] == "esriSpatialRelContains"
                else self.reaching
            )
            return _resp({"objectIdFieldName": "OBJECTID", "objectIds": ids})
        if url.endswith("/query") and sent.get("objectIds"):
            self.calls.append((url, sent))
            return _resp(
                {
                    "features": [
                        {"attributes": {"OBJECTID": int(i), "NAME": f"n{i}"}}
                        for i in sent["objectIds"].split(",")
                    ]
                }
            )
        return await super().__call__(method, url, params=params, data=data)


def _container(plugin, ring=None):
    ring = ring or _rect(0, 0, 200, 200)
    plugin._fetch_filter_polygon = AsyncMock(
        return_value={"rings": [ring], "spatialReference": {"wkid": 4326}}
    )
    return ring


class TestFeaturesWhollyInsideCount:
    @pytest.mark.asyncio
    async def test_inside_near_the_edge_is_returned(self, plugin):
        ring = _container(plugin)
        up = IdsUpstream(reaching=[5, 2], inside=[9, 2])
        plugin._send = up
        info = {}
        rows = await plugin.spatial_query_polygon(
            ITEM, filter_item_id="f" * 32, info=info, edge_tolerance=True
        )
        assert [r["OBJECTID"] for r in rows] == [2, 5, 9]
        assert "total_count" not in info
        by_rel = {
            p["spatialRel"]: json.loads(p["geometry"])["rings"]
            for _, p in up.calls
            if p.get("returnIdsOnly")
        }
        # Wholly-inside is asked of the area as drawn; reaching-in of
        # the shrunk one.
        assert by_rel["esriSpatialRelContains"] == [ring]
        assert _areas(by_rel["esriSpatialRelIntersects"]) == pytest.approx(
            [184 * 184], abs=20
        )

    @pytest.mark.asyncio
    async def test_more_than_the_limit_reports_the_true_total(self, plugin):
        _container(plugin)
        plugin._send = IdsUpstream(reaching=list(range(40)), inside=[77])
        info = {}
        rows = await plugin.spatial_query_polygon(
            ITEM,
            filter_item_id="f" * 32,
            info=info,
            edge_tolerance=True,
            limit=10,
        )
        assert [r["OBJECTID"] for r in rows] == list(range(10))
        assert info["total_count"] == 41

    @pytest.mark.asyncio
    async def test_no_ids_is_an_empty_answer_without_a_fetch(self, plugin):
        _container(plugin)
        up = IdsUpstream(reaching=[], inside=None)
        plugin._send = up
        rows = await plugin.spatial_query_polygon(
            ITEM, filter_item_id="f" * 32, edge_tolerance=True
        )
        assert rows == []
        assert not [p for _, p in up.calls if p.get("objectIds")]

    @pytest.mark.asyncio
    async def test_a_failed_ids_lookup_falls_back_to_the_shrunk_area(
        self, plugin
    ):
        _container(plugin)
        up = IdsUpstream(reaching=[], inside=[], ids_error=True)
        plugin._send = up
        rows = await plugin.spatial_query_polygon(
            ITEM, filter_item_id="f" * 32, edge_tolerance=True
        )
        assert len(rows) == 3
        last = up.calls[-1][1]
        assert last["spatialRel"] == "esriSpatialRelIntersects"
        assert "objectIds" not in last

    @pytest.mark.asyncio
    async def test_point_layers_and_plain_queries_ask_once(self, plugin):
        _container(plugin)
        up = IdsUpstream(
            reaching=[1], inside=[2], layer=_layer("esriGeometryPoint")
        )
        plugin._send = up
        await plugin.spatial_query_polygon(
            ITEM, filter_item_id="f" * 32, edge_tolerance=True
        )
        assert not [p for _, p in up.calls if p.get("returnIdsOnly")]


class TestEmptyFilterResultSaysTheRule:
    @pytest.mark.asyncio
    async def test_empty_result_carries_the_edge_caveat(self, plugin):
        _container(plugin)
        plugin._send = IdsUpstream(reaching=[], inside=[])
        plugin._get_record_count = AsyncMock(return_value=1)
        result = await plugin.execute_tool(
            "filter_by_polygon",
            {
                "source_item_id": ITEM,
                "container_item_id": "f" * 32,
                "container_where": "NAME='x'",
            },
        )
        assert result.success, result.error_message
        assert result.structured_content["rows"] == []
        assert "edge_tolerance" in _codes(result)
        assert "wholly inside" in _text(result)


class TestReloadCheckOnAnyResult:
    @pytest.mark.asyncio
    async def test_a_low_but_non_empty_result_rereads_stale_metadata(
        self, plugin
    ):
        up = Upstream(rows=3, layer=_layer(schema_edit_age_s=86400))
        plugin._send = up
        await plugin.execute_tool("query_data", {"item_id": ITEM})
        # The reload starts; the cached copy predates it.
        up.layer = _layer(schema_edit_age_s=30)
        url = f"{ROOT}/0"
        expires, data = plugin._meta_cache[url]
        plugin._meta_cache[url] = (expires - 600, data)
        result = await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert result.structured_content["rows"]
        assert "layer_reloading" in _codes(result)

    @pytest.mark.asyncio
    async def test_a_fresh_copy_is_trusted(self, plugin):
        up = Upstream(rows=3, layer=_layer(schema_edit_age_s=86400))
        plugin._send = up
        await plugin.execute_tool("query_data", {"item_id": ITEM})
        before = len([u for u, _ in up.calls if u == f"{ROOT}/0"])
        await plugin.execute_tool("query_data", {"item_id": ITEM})
        assert len([u for u, _ in up.calls if u == f"{ROOT}/0"]) == before

    @pytest.mark.asyncio
    async def test_a_failed_reread_keeps_and_uses_the_cached_copy(
        self, plugin
    ):
        url = f"{ROOT}/0"
        stale = _layer(schema_edit_age_s=120)
        import time as _time

        plugin._meta_cache[url] = (
            _time.monotonic() + plugin.META_CACHE_TTL_S - 600,
            stale,
        )

        async def down(*a, **k):
            raise RuntimeError("down")

        plugin._send = down
        caveat = await plugin._reload_caveat(url)
        assert caveat and caveat["code"] == "layer_reloading"
        assert url in plugin._meta_cache
