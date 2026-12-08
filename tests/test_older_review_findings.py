"""Findings from the 2026-12-07 review of v1.4.1 that were left open,
each reproduced before it was fixed, and two gaps in the 8 m boundary
rule found while fixing it.
"""

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest
from jsonschema import Draft202012Validator

from arcgis_hub.where_validator import WhereValidator
from core.interfaces import ToolInputError
from tests import test_layer_choice_and_reload as base
from tests.profile import ExamplePlugin
from tests.test_layer_choice_and_reload import ITEM, Upstream, _layer, _resp

plugin = base.plugin


# ── WHERE clauses the validator wrongly refused ───────────────────────


FIELDS = ["NAME", "VALUE", "EDIT_DATE", "dbo.Parcels.OWNER"]


class TestValidStandardSqlIsAccepted:
    @pytest.mark.parametrize(
        "where",
        [
            "SUBSTRING(NAME FROM 1 FOR 3) = 'ABC'",
            "TRIM(BOTH ' ' FROM NAME) = 'X'",
            "TRIM(LEADING '0' FROM NAME) = '7'",
            "trim(trailing from NAME) = 'X'",
            "TRUNCATE(VALUE, 0) = 5",
            "LOG10(VALUE) > 2",
            "SIGN(VALUE) = 1",
            "COS(VALUE) > 0",
            "NAME = N'Muldoon'",
            "dbo.Parcels.OWNER = 'X'",
            "CAST(VALUE AS DOUBLE PRECISION) > 1",
            "NAME = CURRENT_USER",
        ],
    )
    def test_accepted(self, where):
        WhereValidator.validate_against_schema(
            WhereValidator.validate(where), FIELDS
        )

    @pytest.mark.parametrize(
        "where",
        [
            "1=1 FROM x",
            "NAME FROM x",
            "TRIM(NAME) FROM x",
            "SUBSTRING(NAME, 1) FROM x",
            "TRUNCATE TABLE x",
            "SUBSTRING(NAME FROM 1) IN (SELECT 1)",
            "TRIM(BOTH (NAME) FROM x) FROM y",
            "NAME = 'x' UNION SELECT 1",
        ],
    )
    def test_the_rest_is_still_refused(self, where):
        with pytest.raises(ToolInputError):
            WhereValidator.validate(where)

    def test_an_unknown_dotted_name_is_named_whole(self):
        with pytest.raises(ToolInputError) as e:
            WhereValidator.validate_against_schema(
                "dbo.Parcels.OWNR = 'X'", FIELDS
            )
        assert "'dbo.Parcels.OWNR'" in str(e.value)
        assert "dbo.Parcels.OWNER" in str(e.value)

    def test_a_typo_is_still_caught(self):
        with pytest.raises(ToolInputError):
            WhereValidator.validate_against_schema("NAMEE = 'x'", FIELDS)


# ── a colon in a search topic ─────────────────────────────────────────


class TestColonInATopic:
    def test_a_colon_does_not_make_a_field_qualifier(self):
        """'zoning: R-1' searched a field called zoning, found nothing,
        and so hid the zoning layer."""
        assert ExamplePlugin._user_query_clause("zoning: R-1") == (
            "(zoning R-1)"
        )
        assert ExamplePlugin._user_query_clause("owner:someone") == (
            "(owner someone)"
        )
        assert ExamplePlugin._user_query_clause(" : ") == ""

    @pytest.mark.asyncio
    async def test_subject_and_value_is_searched_by_its_subject(self, plugin):
        asked = []

        async def search(q, limit):
            asked.append(q)
            return [
                {
                    "id": "c" * 32,
                    "title": "Zoning",
                    "type": "Feature Service",
                    "url": "https://services2.arcgis.com/x/Zoning/FeatureServer",
                }
            ]

        plugin._run_search = search
        result = await plugin.execute_tool(
            "find_gis_content", {"topic": "zoning: R-1"}
        )
        assert result.success, result.error_message
        assert asked and all("(zoning)" in q for q in asked)
        assert not any("R-1" in q for q in asked)
        s = result.structured_content
        assert s["caveats"][0]["code"] == "topic_subject_only"
        assert "'R-1'" in s["caveats"][0]["message"]
        assert result.content[0]["text"].startswith("**NOTE:** Searched")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("topic", ["zoning", ": zoning", "zoning:"])
    async def test_other_topics_carry_no_note(self, plugin, topic):
        plugin._run_search = AsyncMock(return_value=[])
        plugin._field_name_fallback = AsyncMock(return_value=([], 0))
        result = await plugin.execute_tool(
            "find_gis_content", {"topic": topic}
        )
        assert result.success, result.error_message
        assert "topic_subject_only" not in [
            c["code"] for c in result.structured_content["caveats"]
        ]


# ── count-only aggregate on a layer without OBJECTID ──────────────────


class _Stop(Exception):
    pass


async def _count_only_out_fields(plugin, source_meta):
    asked = {}

    async def fetch(layer_url, where, out_fields, limit, **kw):
        asked["out_fields"] = out_fields
        raise _Stop()

    with patch.object(
        plugin, "_fetch_aggregation_polygons",
        AsyncMock(return_value=[{"group": "A", "geometry": {
            "type": "Polygon",
            "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
        }}]),
    ), patch.object(
        plugin, "_resolve_layer_url",
        AsyncMock(return_value="https://services.arcgis.com/x/FeatureServer/0"),
    ), patch.object(
        plugin, "_fetch_layer_meta", AsyncMock(return_value=source_meta)
    ), patch.object(plugin, "_paged_geojson_fetch", fetch):
        with pytest.raises(_Stop):
            await plugin._aggregate_by_polygon(
                {
                    "source_item_id": "a" * 32,
                    "aggregation_item_id": "b" * 32,
                    "group_by_field": "NAME",
                }
            )
    return asked["out_fields"]


class TestCountOnlyAggregateAsksForARealField:
    @pytest.mark.asyncio
    async def test_fid_layer(self, plugin):
        meta = {
            "geometryType": "esriGeometryPoint",
            "objectIdField": "FID",
            "fields": [
                {"name": "FID", "type": "esriFieldTypeOID"},
                {"name": "NAME", "type": "esriFieldTypeString"},
            ],
        }
        assert await _count_only_out_fields(plugin, meta) == "FID"

    @pytest.mark.asyncio
    async def test_layer_declaring_no_object_id(self, plugin):
        meta = {
            "geometryType": "esriGeometryPoint",
            "fields": [{"name": "NAME", "type": "esriFieldTypeString"}],
        }
        assert await _count_only_out_fields(plugin, meta) == "NAME"


# ── coverage_by_polygon with an attribute as the area ─────────────────


_COV_META = {
    "geometryType": "esriGeometryPolygon",
    "extent": {"spatialReference": {"wkid": 102100, "latestWkid": 3857}},
    "fields": [
        {"name": "Parcel_ID", "type": "esriFieldTypeString"},
        {"name": "Shape__Area", "type": "esriFieldTypeDouble"},
        {"name": "Lot_Size", "type": "esriFieldTypeDouble"},
        {"name": "Bldg_SqFt", "type": "esriFieldTypeDouble"},
    ],
}


def _cov_features():
    lot = {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
        },
        "properties": {
            "Parcel_ID": "A", "Shape__Area": 4000.0, "Lot_Size": 10000.0,
        },
    }
    bldg = {
        "type": "Feature",
        "id": 1,
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6], [0.4, 0.4]]
            ],
        },
        "properties": {"Shape__Area": 856.0, "Bldg_SqFt": 2140.0},
    }
    return [lot], [bldg]


async def _coverage(plugin, **area_fields):
    targets, overlay = _cov_features()

    def fetch(layer_url, where, out_fields, limit, extra_params=None,
              method="get"):
        return list(targets) if ("a" * 32) in layer_url else list(overlay)

    with patch.object(
        plugin, "_resolve_layer_url",
        AsyncMock(side_effect=lambda i: f"https://services2.arcgis.com/x/{i}/FeatureServer/0"),
    ), patch.object(
        plugin, "_fetch_layer_meta", AsyncMock(return_value=_COV_META)
    ), patch.object(
        plugin, "_paged_geojson_fetch", AsyncMock(side_effect=fetch)
    ), patch.object(plugin, "_safe_layer_meta", AsyncMock(return_value={})):
        return await plugin._coverage_by_polygon(
            {
                "target_item_id": "a" * 32,
                "overlay_item_id": "b" * 32,
                "target_id_field": "Parcel_ID",
                **area_fields,
            }
        )


class TestCoverageAreaFields:
    @pytest.mark.parametrize(
        "name,expected",
        [
            ("Shape__Area", True), ("Shape_Area", True), ("SHAPE.AREA", True),
            ("Shape.STArea()", True), ("shape_starea", True),
            ("Lot_Size", False), ("Bldg_SqFt", False), ("GIS_Acres", False),
            ("Shape__Length", False), ("", False),
        ],
    )
    def test_which_fields_are_the_geometry_area(self, name, expected):
        assert ExamplePlugin._is_shape_area_field(name) is expected

    @pytest.mark.asyncio
    async def test_default_fields_are_unchanged(self, plugin):
        text, s = await _coverage(plugin)
        assert "| A | 21.4% |" in text
        assert "area_units_corrected" in [c["code"] for c in s["caveats"]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields",
        [
            {"target_area_field": "Lot_Size"},
            {"overlay_area_field": "Bldg_SqFt"},
        ],
    )
    async def test_an_attribute_against_the_geometry_area_is_refused(
        self, plugin, fields
    ):
        """Lot_Size (square feet) was 'corrected' as if it were Web
        Mercator square metres: a lot 21.4% covered read as 8.6%."""
        with pytest.raises(ToolInputError) as e:
            await _coverage(plugin, **fields)
        assert "unlike units" in str(e.value)
        assert "Shape__Area" in str(e.value)

    @pytest.mark.asyncio
    async def test_two_attributes_are_compared_as_stored(self, plugin):
        text, s = await _coverage(
            plugin,
            target_area_field="Lot_Size",
            overlay_area_field="Bldg_SqFt",
        )
        assert "| A | 21.4% |" in text
        (caveat,) = [
            c for c in s["caveats"] if c["code"] == "area_units_uncorrected"
        ]
        assert "attributes" in caveat["message"]
        assert "same unit" in caveat["message"]


# ── distinct values of a date field ───────────────────────────────────


class DistinctUpstream(Upstream):
    def __init__(self, field, values, **kw):
        super().__init__(**kw)
        self.field, self.values = field, values

    async def __call__(self, method, url, params=None, data=None, **kw):
        sent = dict(params or data or {})
        if url.endswith("/query") and sent.get("returnDistinctValues"):
            self.calls.append((url, sent))
            return _resp(
                {
                    "features": [
                        {"attributes": {self.field: v}} for v in self.values
                    ]
                }
            )
        return await super().__call__(method, url, params=params, data=data)


def _dated_layer():
    meta = _layer()
    meta["fields"].append({"name": "EDIT_DATE", "type": "esriFieldTypeDate"})
    return meta


class TestDistinctDateValues:
    @pytest.mark.asyncio
    async def test_dates_are_readable_and_the_where_advice_is_right(
        self, plugin
    ):
        """A date came back as `1714521600000` with the advice to paste
        it into field='<value>', which matches nothing."""
        plugin._send = DistinctUpstream(
            "EDIT_DATE", [1714521600000, 1717200000000], layer=_dated_layer()
        )
        result = await plugin.execute_tool(
            "get_distinct_values", {"item_id": ITEM, "field": "EDIT_DATE"}
        )
        assert result.success, result.error_message
        text = result.content[0]["text"]
        assert "2024-05-01" in text and "2024-06-01" in text
        assert "EDIT_DATE >= DATE '2024-05-01'" in text
        assert "EDIT_DATE='<paste" not in text
        s = result.structured_content
        Draft202012Validator(
            ExamplePlugin.DISTINCT_VALUES_OUTPUT_SCHEMA
        ).validate(s)
        # The stored values stay as stored.
        assert s["values"] == [1714521600000, 1717200000000]
        (caveat,) = [c for c in s["caveats"] if c["code"] == "date_values"]
        assert "DATE '2024-05-01'" in caveat["message"]

    @pytest.mark.asyncio
    async def test_other_fields_are_unchanged(self, plugin):
        plugin._send = DistinctUpstream("NAME", ["A", "B"])
        result = await plugin.execute_tool(
            "get_distinct_values", {"item_id": ITEM, "field": "NAME"}
        )
        text = result.content[0]["text"]
        assert "- `A`" in text
        assert "NAME='<paste a value above>'" in text
        assert "date_values" not in [
            c["code"] for c in result.structured_content["caveats"]
        ]


# ── filter_by_polygon: a small whole answer is complete ───────────────


class TestFilterByPolygonSaysWhenItIsComplete:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("ids,complete,total", [([4, 7], True, 2), ([], True, 0)])
    async def test_summary(self, plugin, ids, complete, total):
        from tests.test_edge_tolerance_review import IdsUpstream, _container

        _container(plugin)
        plugin._send = IdsUpstream(reaching=ids, inside=[])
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
        summary = result.structured_content["summary"]
        assert summary["returned"] == len(ids)
        assert summary["complete"] is complete
        assert summary["total_count"] == total
        assert summary["truncated"] is False

    @pytest.mark.asyncio
    async def test_a_cut_result_is_not_called_complete(self, plugin):
        from tests.test_edge_tolerance_review import IdsUpstream, _container

        _container(plugin)
        plugin._send = IdsUpstream(reaching=list(range(40)), inside=[])
        plugin._get_record_count = AsyncMock(return_value=1)
        result = await plugin.execute_tool(
            "filter_by_polygon",
            {
                "source_item_id": ITEM,
                "container_item_id": "f" * 32,
                "container_where": "NAME='x'",
                "limit": 10,
            },
        )
        summary = result.structured_content["summary"]
        assert summary["total_count"] == 40
        assert summary["complete"] is False


# ── spanning tool: a narrow feature wholly inside one area ────────────


def _box(x0, y0, x1, y1):
    return {
        "type": "Polygon",
        "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]],
    }


CLS = [
    {"geometry": _box(-150.0, 61.0, -149.9, 61.1), "properties": {"Z": "R-1"}},
    {"geometry": _box(-149.9, 61.0, -149.8, 61.1), "properties": {"Z": "B-3"}},
]


async def _span(plugin, reaching, all_ids, contained, src_geom="esriGeometryPolygon"):
    """reaching / contained: {zone: [ids]}; returns (result, posts)."""
    posts = []

    def zone_of(geom_json):
        xs = [p[0] for r in json.loads(geom_json)["rings"] for p in r]
        return "R-1" if max(xs) < -149.9 + 1e-6 else "B-3"

    async def send(method, url, params=None, data=None, **kw):
        sent = dict(params or data or {})
        posts.append(sent)
        r = Mock()
        r.status_code = 200
        r.raise_for_status = Mock()
        if sent.get("returnExtentOnly"):
            r.json.return_value = {}
        elif sent.get("returnIdsOnly") and "geometry" not in sent:
            r.json.return_value = {"objectIds": all_ids}
        elif sent.get("returnIdsOnly"):
            zone = zone_of(sent["geometry"])
            if sent["spatialRel"] == "esriSpatialRelContains":
                asked = {int(i) for i in sent["objectIds"].split(",")}
                ids = [i for i in contained.get(zone, []) if i in asked]
            else:
                ids = reaching.get(zone, [])
            r.json.return_value = {"objectIds": ids}
        else:
            r.json.return_value = {
                "features": [
                    {"attributes": {"OBJECTID": int(i), "Parcel_ID": f"p{i}"}}
                    for i in (sent.get("objectIds") or "").split(",")
                    if i
                ]
            }
        return r

    src_meta = {
        "geometryType": src_geom,
        "fields": [
            {"name": "OBJECTID", "type": "esriFieldTypeOID"},
            {"name": "Parcel_ID", "type": "esriFieldTypeString"},
        ],
    }
    cls_meta = {
        "geometryType": "esriGeometryPolygon",
        "fields": [{"name": "Z", "type": "esriFieldTypeString"}],
    }
    with patch.object(
        plugin, "_resolve_layer_url",
        AsyncMock(side_effect=["https://x/src/0", "https://x/cls/0"]),
    ), patch.object(
        plugin, "_fetch_layer_meta", AsyncMock(side_effect=[cls_meta, src_meta])
    ), patch.object(
        plugin, "_get_record_count", AsyncMock(return_value=len(all_ids))
    ), patch.object(
        plugin, "_paged_geojson_fetch", AsyncMock(return_value=CLS)
    ):
        plugin._send = send
        out = await plugin._find_features_spanning_classifications(
            {
                "source_item_id": "a" * 32,
                "classification_item_id": "b" * 32,
                "classification_field": "Z",
            }
        )
    return out, posts


class TestSpanningSeesNarrowFeaturesInsideOneArea:
    @pytest.mark.asyncio
    async def test_a_narrow_lot_is_counted_in_its_zone(self, plugin):
        """Lot 3 is too narrow to reach the shrunk interior of R-1 and
        touched no value at all; it lies wholly inside R-1."""
        (text, s), posts = await _span(
            plugin,
            reaching={"R-1": [1, 2], "B-3": [2]},
            all_ids=[1, 2, 3],
            contained={"R-1": [1, 3]},
        )
        assert "touches 1 distinct value(s): 2 feature(s)" in text
        assert "touches 2 distinct value(s): 1 feature(s)" in text
        assert s["summary"]["qualifying"] == 1
        second = [
            p for p in posts
            if p.get("spatialRel") == "esriSpatialRelContains"
        ]
        # Only the unmatched feature is asked about, once per value.
        assert len(second) == 2
        assert {p["objectIds"] for p in second} == {"3"}

    @pytest.mark.asyncio
    async def test_nothing_unmatched_costs_no_second_look(self, plugin):
        _, posts = await _span(
            plugin,
            reaching={"R-1": [1], "B-3": [2]},
            all_ids=[1, 2],
            contained={},
        )
        assert not [
            p for p in posts
            if p.get("spatialRel") == "esriSpatialRelContains"
        ]

    @pytest.mark.asyncio
    async def test_point_sources_have_no_second_look(self, plugin):
        _, posts = await _span(
            plugin,
            reaching={"R-1": [1]},
            all_ids=[1, 2],
            contained={"B-3": [2]},
            src_geom="esriGeometryPoint",
        )
        assert not [
            p for p in posts
            if p.get("spatialRel") == "esriSpatialRelContains"
        ]
