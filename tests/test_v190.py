"""v1.9.0: coverage overlay queries run a few at a time; a shape in
several parts is placed by its largest part.

- coverage_by_polygon sent its overlay queries one after another, so an
  800-target call was sixteen round trips long. They now overlap, up to
  COVERAGE_BATCH_CONCURRENCY at once, and the answer is the same
  whichever returns first.
- A feature in two parts lying north and south of each other has its
  centroid in the gap. The sweep at that latitude crosses neither part,
  and the last resort was the first corner of the first part: a point
  on the boundary, which could belong to the neighbouring district.
"""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from arcgis_hub.plugin import UpstreamTimeoutError
from tests.profile import ExampleConfig, ExamplePlugin

LAYER = "https://services.arcgis.com/org123/arcgis/rest/services/X/FeatureServer/0"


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


def _box(x0, y0, x1, y1):
    return {
        "type": "Polygon",
        "coordinates": [[[x0, y0], [x0, y1], [x1, y1], [x1, y0], [x0, y0]]],
    }


def _meta():
    return {
        "geometryType": "esriGeometryPolygon",
        "extent": {"spatialReference": {"wkid": 3857, "latestWkid": 3857}},
        "objectIdField": "OBJECTID",
        "fields": [
            {"name": "PID", "type": "esriFieldTypeString"},
            {"name": "Shape__Area", "type": "esriFieldTypeDouble"},
            {"name": "OBJECTID", "type": "esriFieldTypeOID"},
        ],
    }


N_LOTS = 12


def _lot(i):
    x0 = -150.0 + i * 0.002
    return _box(x0, 61.199, x0 + 0.002, 61.201)


def _building(i):
    x0 = -150.0 + i * 0.002
    return _box(x0 + 0.0005, 61.1995, x0 + 0.0015, 61.2005)


async def _run(plugin, overlay):
    """Coverage over N_LOTS lots, one overlay query per lot. ``overlay``
    is called with the lot index and returns that query's features."""

    async def paged(url, where, out_fields, limit, extra_params=None, method="get"):
        if extra_params is None:
            return [
                {
                    "geometry": _lot(i),
                    "properties": {"PID": f"L{i}", "Shape__Area": 1000.0},
                }
                for i in range(N_LOTS)
            ]
        x0 = float(extra_params["geometry"].split("[[[")[1].split(",")[0])
        return await overlay(round((x0 + 150.0) / 0.002))

    with (
        patch.object(plugin, "_resolve_layer_url", AsyncMock(return_value=LAYER)),
        patch.object(plugin, "_fetch_layer_meta", AsyncMock(return_value=_meta())),
        patch.object(plugin, "_paged_geojson_fetch", new=paged),
        patch.object(plugin, "_safe_layer_meta", AsyncMock(return_value={})),
        patch.object(
            plugin,
            "_coverage_batches",
            new=lambda parcels: [
                ([p], [p["geom"]["coordinates"]]) for p in parcels
            ],
        ),
    ):
        _, structured = await plugin._coverage_by_polygon(
            {
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "PID",
            }
        )
    return {row["id"]: row["coverage_pct"] for row in structured["rows"]}


class TestOverlayQueriesOverlap:
    @pytest.mark.asyncio
    async def test_several_run_at_once_but_no_more_than_the_limit(self, plugin):
        running = peak = 0

        async def overlay(i):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return [
                {
                    "id": i,
                    "geometry": _building(i),
                    "properties": {"Shape__Area": 100.0 + i, "OBJECTID": i},
                }
            ]

        pct = await _run(plugin, overlay)
        assert peak == plugin.COVERAGE_BATCH_CONCURRENCY
        assert pct == {
            f"L{i}": pytest.approx((100.0 + i) / 10.0) for i in range(N_LOTS)
        }

    @pytest.mark.asyncio
    async def test_the_answer_does_not_depend_on_which_returns_first(self, plugin):
        # Every query returns its own building and its right-hand
        # neighbour's, and later lots answer sooner.
        async def overlay(i):
            await asyncio.sleep(0.002 * (N_LOTS - i))
            return [
                {
                    "id": j,
                    "geometry": _building(j),
                    "properties": {"Shape__Area": 100.0 + j, "OBJECTID": j},
                }
                for j in (i, i + 1)
                if j < N_LOTS
            ]

        pct = await _run(plugin, overlay)
        assert pct == {
            f"L{i}": pytest.approx((100.0 + i) / 10.0) for i in range(N_LOTS)
        }

    @pytest.mark.asyncio
    async def test_one_failure_stops_the_rest_and_is_raised(self, plugin):
        started = finished = 0

        async def overlay(i):
            nonlocal started, finished
            started += 1
            if i == 1:
                raise UpstreamTimeoutError("upstream timed out")
            await asyncio.sleep(0.05)
            finished += 1
            return []

        with pytest.raises(UpstreamTimeoutError):
            await _run(plugin, overlay)
        # What was in flight was cancelled, and the queue behind the
        # limit was not sent (the failed query's slot lets one more
        # start before the cancellation lands).
        assert started <= plugin.COVERAGE_BATCH_CONCURRENCY + 1
        assert finished == 0


class TestAShapeInSeveralPartsIsPlacedByItsLargestPart:
    BIG = _box(-150.00, 61.30, -149.90, 61.40)["coordinates"]
    # Nearly as large, well to the south: the centroid of the two is in
    # the gap between them.
    SOUTH = _box(-150.00, 61.00, -149.90, 61.09)["coordinates"]
    SMALL = _box(-150.00, 61.00, -149.99, 61.01)["coordinates"]

    def test_parts_north_and_south_of_each_other(self):
        # The southern part is listed first: the old last resort
        # returned its first corner, (-150.0, 61.0).
        geom = {"type": "MultiPolygon", "coordinates": [self.SOUTH, self.BIG]}
        centroid = ExamplePlugin._geometry_centroid(geom)
        assert not ExamplePlugin._geometry_contains_point(geom, centroid)
        pt = ExamplePlugin._geometry_representative_point(geom)
        assert pt == pytest.approx((-149.95, 61.35))
        assert ExamplePlugin._feature_to_point(geom, "auto") == pytest.approx(pt)

    def test_parts_side_by_side_use_the_larger_one(self):
        # East-west: the sweep at the centroid's latitude crosses both
        # parts and took the WIDER one, here a strip a fifth the area.
        strip = _box(-150.50, 61.345, -150.30, 61.355)["coordinates"]
        geom = {"type": "MultiPolygon", "coordinates": [strip, self.BIG]}
        centroid = ExamplePlugin._geometry_centroid(geom)
        assert not ExamplePlugin._geometry_contains_point(geom, centroid)
        pt = ExamplePlugin._geometry_representative_point(geom)
        assert pt == pytest.approx((-149.95, 61.35))

    def test_the_largest_part_is_a_ring_around_a_hole(self):
        # Its own centroid is in the hole: the point must still be on it.
        outer = _box(-150.0, 61.3, -149.9, 61.4)["coordinates"][0]
        hole = _box(-149.99, 61.31, -149.91, 61.39)["coordinates"][0]
        geom = {
            "type": "MultiPolygon",
            "coordinates": [self.SMALL, [outer, hole]],
        }
        pt = ExamplePlugin._geometry_representative_point(geom)
        assert ExamplePlugin._geometry_contains_point(
            {"type": "Polygon", "coordinates": [outer, hole]}, pt
        )

    def test_a_centroid_inside_a_part_is_kept(self):
        # Unchanged: two parts with the overall centroid inside the big
        # one.
        near = _box(-149.95, 61.29, -149.94, 61.295)["coordinates"]
        geom = {"type": "MultiPolygon", "coordinates": [near, self.BIG]}
        pt = ExamplePlugin._geometry_representative_point(geom)
        assert pt == pytest.approx(ExamplePlugin._geometry_centroid(geom))

    def test_one_part_is_handled_as_before(self):
        geom = {"type": "MultiPolygon", "coordinates": [self.BIG]}
        pt = ExamplePlugin._geometry_representative_point(geom)
        assert pt == pytest.approx((-149.95, 61.35))
