"""The spanning tool reads the classification polygons near the source
features, not an arbitrary first part of the layer.

Anchorage's zoning layer has 1,703 polygons and the tool read 1,000 of
them. A parcel lying wholly in PR was reported as spanning PLI and R-3,
its neighbours, because the PR polygon was not among the 1,000.
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from jsonschema import Draft202012Validator

from tests.profile import ExampleConfig, ExamplePlugin


@pytest.fixture
def plugin():
    cfg = {
        "portal_base_url": "https://muniorg.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "c34ed10758ec4f4eb8aa6826ee5be3ff",
        "org_id": "Ce3DhLRthdwbHlfF",
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.org/gallery",
        "timeout": 20,
    }
    p = ExamplePlugin(cfg)
    p.plugin_config = ExampleConfig(**cfg)
    p.ARCGIS_RETRY_BACKOFF_S = 0
    return p


def _box(x0, y0, x1, y1):
    return {
        "type": "Polygon",
        "coordinates": [
            [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
        ],
    }


ARGS = {
    "source_item_id": "a" * 32,
    "classification_item_id": "b" * 32,
    "classification_field": "ZONE",
}
CLS_META = {
    "geometryType": "esriGeometryPolygon",
    "fields": [{"name": "ZONE", "type": "esriFieldTypeString"}],
}
SRC_META = {
    "geometryType": "esriGeometryPolygon",
    "fields": [
        {"name": "OBJECTID", "type": "esriFieldTypeOID"},
        {"name": "Parcel_ID", "type": "esriFieldTypeString"},
    ],
}
POLYS = [
    {"geometry": _box(0, 0, 1, 1), "properties": {"ZONE": "PR"}},
    {"geometry": _box(1, 0, 2, 1), "properties": {"ZONE": "R-3"}},
]


def _response(payload):
    resp = Mock()
    resp.status_code = 200
    resp.raise_for_status = Mock()
    resp.json.return_value = payload
    return resp


async def _run(plugin, extent, polys, cls_count=None):
    """Run the tool; returns (result or exception, paged-fetch mock)."""

    async def fake_get(url, params=None, **kw):
        if (params or {}).get("returnExtentOnly"):
            if isinstance(extent, Exception):
                raise extent
            return _response(extent)
        return _response({"features": []})

    async def fake_post(url, data=None, **kw):
        if (data or {}).get("objectIds"):
            return _response(
                {
                    "features": [
                        {"attributes": {"OBJECTID": 7, "Parcel_ID": "1"}}
                    ]
                }
            )
        return _response({"objectIds": [7]})

    paged = AsyncMock(return_value=polys)
    counts = AsyncMock(side_effect=[1, cls_count])
    with patch.object(
        plugin, "_resolve_layer_url",
        AsyncMock(side_effect=["https://x/src/0", "https://x/cls/0"]),
    ), patch.object(
        plugin, "_fetch_layer_meta",
        AsyncMock(side_effect=[CLS_META, SRC_META]),
    ), patch.object(plugin, "_get_record_count", counts), patch.object(
        plugin, "_paged_geojson_fetch", paged
    ):
        plugin.client = Mock()
        plugin.client.get = fake_get
        plugin.client.post = fake_post
        try:
            out = await plugin._find_features_spanning_classifications(
                dict(ARGS)
            )
        except Exception as exc:  # returned for the caller to inspect
            out = exc
    return out, paged


EXTENT = {"extent": {"xmin": -149.9, "ymin": 61.1, "xmax": -149.8, "ymax": 61.2}}


class TestClassificationReadIsLimitedToTheSourceExtent:
    @pytest.mark.asyncio
    async def test_fetch_carries_the_padded_source_envelope(self, plugin):
        out, paged = await _run(plugin, EXTENT, POLYS)
        assert not isinstance(out, Exception), out
        extra = paged.call_args.kwargs["extra_params"]
        assert extra["geometryType"] == "esriGeometryEnvelope"
        assert extra["inSR"] == "4326"
        xmin, ymin, xmax, ymax = map(float, extra["geometry"].split(","))
        assert xmin < -149.9 < -149.8 < xmax
        assert ymin < 61.1 < 61.2 < ymax
        assert xmax - xmin < 0.11

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extent",
        [
            RuntimeError("down"),
            {},
            {"extent": {"xmin": "NaN", "ymin": "NaN",
                        "xmax": "NaN", "ymax": "NaN"}},
            {"extent": {"xmin": 1e6, "ymin": 2e6, "xmax": 3e6, "ymax": 4e6}},
            {"error": {"code": 400, "message": "not supported"}},
        ],
    )
    async def test_unknown_extent_reads_the_whole_layer(
        self, plugin, extent
    ):
        out, paged = await _run(plugin, extent, POLYS)
        assert not isinstance(out, Exception), out
        assert paged.call_args.kwargs["extra_params"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cls_count", [40, None])
    async def test_no_polygon_near_the_source_is_an_answer_not_an_error(
        self, plugin, cls_count
    ):
        """'Which Girdwood parcels span two flood zones' with no such
        zone near Girdwood is "none", as it was when the whole layer
        was read."""
        out, _ = await _run(plugin, EXTENT, [], cls_count=cls_count)
        assert not isinstance(out, Exception), out
        text, s = out
        assert "lies within the area" in text
        Draft202012Validator(ExamplePlugin.SPANNING_OUTPUT_SCHEMA).validate(s)
        assert s["rows"] == []
        assert s["summary"] == {
            "source_features": 1, "qualifying": 0, "returned": 0
        }
        assert [c["code"] for c in s["caveats"]] == [
            "no_classification_nearby"
        ]

    @pytest.mark.asyncio
    async def test_where_matching_nothing_keeps_its_own_message(
        self, plugin
    ):
        out, _ = await _run(plugin, EXTENT, [], cls_count=0)
        assert "matched no polygons" in str(out)


class TestClassificationCap:
    def test_cap_covers_a_zoning_layer_of_1703_polygons(self):
        assert ExamplePlugin.SPANNING_CLASSIFICATION_LIMIT >= 2000

    @pytest.mark.asyncio
    async def test_a_full_fetch_under_the_cap_is_not_flagged(self, plugin):
        with patch.object(ExamplePlugin, "SPANNING_CLASSIFICATION_LIMIT", 2):
            (_, s), paged = await _run(plugin, EXTENT, POLYS)
        # One more than the cap is requested, so exactly the cap is
        # known to be everything.
        assert paged.call_args.kwargs["limit"] == 3
        assert "classification_cap_reached" not in {
            c["code"] for c in s["caveats"]
        }

    @pytest.mark.asyncio
    async def test_more_polygons_than_the_cap_is_flagged(self, plugin):
        third = {"geometry": _box(2, 0, 3, 1), "properties": {"ZONE": "B-3"}}
        with patch.object(ExamplePlugin, "SPANNING_CLASSIFICATION_LIMIT", 2):
            (text, s), _ = await _run(plugin, EXTENT, POLYS + [third])
        assert "classification_cap_reached" in {
            c["code"] for c in s["caveats"]
        }
        assert "B-3" not in text
