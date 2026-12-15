"""Three additions from the review of two weeks of Claude.ai use of
Anchorage GIS (2026-12-07):

- count_by_field: a client counting streets by owner and maintainer made
  14 calls, one count per value; another made twelve limit=1 calls.
- spatial_query_point with a distance: a client hand-built thin
  rectangles to find the trails and roads near a point.
- A synonym for a topic the catalog files under another word:
  "landmarks" found nothing though a Historic Sites layer exists.
"""

import json
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from tests import test_layer_choice_and_reload as base
from tests.profile import ExamplePlugin
from tests.test_layer_choice_and_reload import (
    ITEM,
    ROOT,
    Upstream,
    _codes,
    _layer,
    _resp,
    _text,
)

plugin = base.plugin
COUNT_SCHEMA = ExamplePlugin.COUNT_BY_FIELD_OUTPUT_SCHEMA


# ── count_by_field ────────────────────────────────────────────────────


class StatsUpstream(Upstream):
    def __init__(self, groups, exceeded=False, error=None, **kw):
        super().__init__(**kw)
        self.groups, self.exceeded, self.error = groups, exceeded, error

    async def __call__(self, method, url, params=None, data=None, **kw):
        sent = dict(params or data or {})
        if url.endswith("/query") and sent.get("outStatistics"):
            self.calls.append((url, sent))
            if self.error:
                return _resp({"error": self.error})
            body = {"features": [{"attributes": g} for g in self.groups]}
            if self.exceeded:
                body["exceededTransferLimit"] = True
            return _resp(body)
        return await super().__call__(method, url, params=params, data=data)

    def stats_calls(self):
        return [(u, p) for u, p in self.calls if p.get("outStatistics")]


def _owner_layer(oid=True):
    meta = _layer()
    meta["fields"] += [
        {"name": "OWNER", "type": "esriFieldTypeString"},
        {
            "name": "STATUS",
            "type": "esriFieldTypeSmallInteger",
            "domain": {
                "type": "codedValue",
                "codedValues": [
                    {"code": 1, "name": "Open"},
                    {"code": 2, "name": "Closed"},
                ],
            },
        },
        {"name": "EDIT_DATE", "type": "esriFieldTypeDate"},
    ]
    if not oid:
        meta.pop("objectIdField", None)
        meta["fields"] = [
            f for f in meta["fields"] if f["type"] != "esriFieldTypeOID"
        ]
    return meta


OWNERS = [
    {"OWNER": "STATE", "row_count": 40},
    {"OWNER": "MOA", "row_count": 300},
    {"OWNER": None, "row_count": 5},
    {"OWNER": "PRIVATE", "row_count": 40},
]


class TestCountByField:
    def test_it_is_listed_with_a_schema_and_layer_index(self, plugin):
        tool = {t.name: t for t in plugin.get_tools()}["count_by_field"]
        assert tool.output_schema == plugin._advertised_output_schema(
            COUNT_SCHEMA
        )
        assert "layer_index" in tool.input_schema["properties"]
        assert tool.input_schema["required"] == ["item_id", "group_by"]

    @pytest.mark.asyncio
    async def test_every_value_with_its_count_in_one_request(self, plugin):
        up = StatsUpstream(OWNERS, layer=_owner_layer())
        plugin._send = up
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        assert result.success, result.error_message
        s = result.structured_content
        Draft202012Validator(COUNT_SCHEMA).validate(s)
        assert [(r["values"]["OWNER"], r["count"]) for r in s["rows"]] == [
            ("MOA", 300), ("PRIVATE", 40), ("STATE", 40), (None, 5),
        ]
        assert s["summary"] == {
            "groups": 4, "returned": 4, "total_records": 385,
            "truncated": False,
        }
        (call,) = up.stats_calls()
        assert call[0] == f"{ROOT}/0/query"
        assert call[1]["groupByFieldsForStatistics"] == "OWNER"
        stat = json.loads(call[1]["outStatistics"])[0]
        # Counted on the object id: COUNT(OWNER) would skip the NULLs.
        assert stat["onStatisticField"] == "OBJECTID"
        assert stat["statisticType"] == "count"
        text = _text(result)
        assert "| `MOA` | 300 |" in text
        assert "| (no value) | 5 |" in text
        assert "**Total records:** 385" in text

    @pytest.mark.asyncio
    async def test_two_fields_make_a_cross_tab(self, plugin):
        up = StatsUpstream(
            [
                {"OWNER": "MOA", "STATUS": 1, "row_count": 7},
                {"OWNER": "MOA", "STATUS": 2, "row_count": 9},
            ],
            layer=_owner_layer(),
        )
        plugin._send = up
        result = await plugin.execute_tool(
            "count_by_field",
            {"item_id": ITEM, "group_by": ["OWNER", "STATUS"]},
        )
        assert result.success, result.error_message
        s = result.structured_content
        Draft202012Validator(COUNT_SCHEMA).validate(s)
        assert s["query"]["group_by"] == ["OWNER", "STATUS"]
        first = s["rows"][0]
        assert first["values"] == {"OWNER": "MOA", "STATUS": 2}
        # The stored code stays the value; the label is beside it.
        assert first["labels"] == {"STATUS": "Closed"}
        assert "Closed (`2`)" in _text(result)
        assert up.stats_calls()[0][1]["groupByFieldsForStatistics"] == (
            "OWNER,STATUS"
        )

    @pytest.mark.asyncio
    async def test_dates_are_labelled(self, plugin):
        plugin._send = StatsUpstream(
            [{"EDIT_DATE": 1714521600000, "row_count": 3}],
            layer=_owner_layer(),
        )
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "EDIT_DATE"}
        )
        row = result.structured_content["rows"][0]
        assert row["values"] == {"EDIT_DATE": 1714521600000}
        assert row["labels"] == {"EDIT_DATE": "2024-05-01"}

    @pytest.mark.asyncio
    async def test_more_groups_than_the_limit(self, plugin):
        plugin._send = StatsUpstream(OWNERS, layer=_owner_layer())
        result = await plugin.execute_tool(
            "count_by_field",
            {"item_id": ITEM, "group_by": "OWNER", "limit": 2},
        )
        s = result.structured_content
        assert [r["count"] for r in s["rows"]] == [300, 40]
        assert s["summary"]["groups"] == 4
        assert s["summary"]["total_records"] == 385
        assert s["summary"]["truncated"] is True
        assert "groups_capped" in _codes(result)

    @pytest.mark.asyncio
    async def test_a_server_that_cut_the_groups_gives_no_total(self, plugin):
        plugin._send = StatsUpstream(
            OWNERS, exceeded=True, layer=_owner_layer()
        )
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        s = result.structured_content
        Draft202012Validator(COUNT_SCHEMA).validate(s)
        assert s["summary"]["total_records"] is None
        assert s["summary"]["truncated"] is True
        assert "groups_incomplete" in _codes(result)
        assert "**Total records:** unknown" in _text(result)

    @pytest.mark.asyncio
    async def test_where_narrows_and_is_checked(self, plugin):
        up = StatsUpstream(OWNERS, layer=_owner_layer())
        plugin._send = up
        await plugin.execute_tool(
            "count_by_field",
            {"item_id": ITEM, "group_by": "OWNER", "where": "STATUS = 1"},
        )
        assert up.stats_calls()[0][1]["where"] == "STATUS = 1"
        bad = await plugin.execute_tool(
            "count_by_field",
            {"item_id": ITEM, "group_by": "OWNER", "where": "STATUSS = 1"},
        )
        assert not bad.success
        assert "STATUSS" in bad.error_message
        assert len(up.stats_calls()) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "group_by,needle",
        [
            ("", "group_by is required"),
            ("OWNR", "not a field on this layer"),
            ("OWNER,STATUS,NAME", "at most 2"),
            ("OWNER; DROP", "Invalid field name"),
        ],
    )
    async def test_bad_group_by(self, plugin, group_by, needle):
        up = StatsUpstream(OWNERS, layer=_owner_layer())
        plugin._send = up
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": group_by}
        )
        assert not result.success
        assert needle in result.error_message
        assert not up.stats_calls()

    @pytest.mark.asyncio
    async def test_nothing_matches(self, plugin):
        plugin._send = StatsUpstream([], layer=_owner_layer())
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        assert result.success
        s = result.structured_content
        Draft202012Validator(COUNT_SCHEMA).validate(s)
        assert s["rows"] == [] and s["summary"]["total_records"] == 0
        assert "nothing to count" in _text(result)

    @pytest.mark.asyncio
    async def test_layer_index_and_the_other_layers_note(self, plugin):
        up = StatsUpstream(OWNERS, layer=_owner_layer())
        plugin._send = up
        default = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        assert "other_layers" in _codes(default)
        picked = await plugin.execute_tool(
            "count_by_field",
            {"item_id": ITEM, "group_by": "OWNER", "layer_index": 2},
        )
        assert up.stats_calls()[-1][0] == f"{ROOT}/2/query"
        assert "other_layers" not in _codes(picked)

    @pytest.mark.asyncio
    async def test_a_layer_without_an_object_id_says_what_is_left_out(
        self, plugin
    ):
        up = StatsUpstream(OWNERS, layer=_owner_layer(oid=False))
        plugin._send = up
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        stat = json.loads(up.stats_calls()[0][1]["outStatistics"])[0]
        assert stat["onStatisticField"] == "OWNER"
        assert "nulls_not_counted" in _codes(result)

    @pytest.mark.asyncio
    async def test_an_upstream_error_is_an_error(self, plugin):
        plugin._send = StatsUpstream(
            [], error={"code": 400, "message": "Statistics not supported"},
            layer=_owner_layer(),
        )
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        assert not result.success
        assert "Count-by-field query failed" in result.error_message

    @pytest.mark.asyncio
    async def test_the_statistic_name_may_come_back_in_another_case(
        self, plugin
    ):
        plugin._send = StatsUpstream(
            [{"OWNER": "MOA", "ROW_COUNT": 3}], layer=_owner_layer()
        )
        result = await plugin.execute_tool(
            "count_by_field", {"item_id": ITEM, "group_by": "OWNER"}
        )
        assert result.structured_content["rows"][0]["count"] == 3


# ── spatial_query_point with a distance ───────────────────────────────


def _point_args(**extra):
    return {"item_id": ITEM, "lon": -149.9, "lat": 61.2, **extra}


def _spatial(up):
    return [
        p for u, p in up.calls
        if u.endswith("/query") and p.get("geometryType")
    ]


class TestPointWithDistance:
    def test_the_arguments_are_declared(self, plugin):
        props = {t.name: t for t in plugin.get_tools()}[
            "spatial_query_point"
        ].input_schema["properties"]
        assert props["distance"]["type"] == "number"
        assert "feet" in props["units"]["enum"]

    @pytest.mark.asyncio
    async def test_a_line_layer_answers_what_is_near(self, plugin):
        up = Upstream(layer=_layer("esriGeometryPolyline"))
        plugin._send = up
        result = await plugin.execute_tool(
            "spatial_query_point", _point_args(distance=500, units="ft")
        )
        assert result.success, result.error_message
        (sent,) = _spatial(up)
        assert sent["distance"] == "500.0"
        assert sent["units"] == "esriSRUnit_Foot"
        assert sent["geometryType"] == "esriGeometryPoint"
        assert "within_distance" in _codes(result)
        assert "within 500 feet" in _text(result)

    @pytest.mark.asyncio
    async def test_without_a_distance_a_line_layer_is_still_refused(
        self, plugin
    ):
        up = Upstream(layer=_layer("esriGeometryPolyline"))
        plugin._send = up
        result = await plugin.execute_tool(
            "spatial_query_point", _point_args()
        )
        assert not result.success
        assert "requires a polygon layer" in result.error_message.replace(
            "without a distance ", ""
        )
        # ...and now says how to ask the question it can answer.
        assert "distance=500, units='feet'" in result.error_message
        assert not _spatial(up)

    @pytest.mark.asyncio
    async def test_a_plain_point_lookup_is_unchanged(self, plugin):
        up = Upstream()
        plugin._send = up
        result = await plugin.execute_tool(
            "spatial_query_point", _point_args()
        )
        assert result.success
        (sent,) = _spatial(up)
        assert "distance" not in sent and "units" not in sent
        assert "within_distance" not in _codes(result)

    @pytest.mark.asyncio
    async def test_zero_is_no_distance(self, plugin):
        up = Upstream()
        plugin._send = up
        result = await plugin.execute_tool(
            "spatial_query_point", _point_args(distance=0)
        )
        assert result.success
        assert "distance" not in _spatial(up)[0]
        assert "within_distance" not in _codes(result)

    @pytest.mark.asyncio
    async def test_nothing_within_the_distance(self, plugin):
        plugin._send = Upstream(rows=0, layer=_layer("esriGeometryPoint"))
        result = await plugin.execute_tool(
            "spatial_query_point", _point_args(distance=0.25, units="miles")
        )
        assert result.success
        assert "are within 0.25 miles of point" in _text(result)
        assert result.structured_content["rows"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra,needle",
        [
            ({"distance": -5}, "finite number >= 0"),
            ({"distance": "far"}, "must be a number"),
            ({"distance": 5, "units": "furlongs"}, "units"),
        ],
    )
    async def test_bad_distance(self, plugin, extra, needle):
        up = Upstream()
        plugin._send = up
        result = await plugin.execute_tool(
            "spatial_query_point", _point_args(**extra)
        )
        assert not result.success
        assert needle in result.error_message
        assert not _spatial(up)


# ── a synonym when the topic finds nothing ────────────────────────────


HISTORIC = {
    "id": "c" * 32,
    "title": "Historic Sites",
    "type": "Feature Service",
    "url": "https://services2.arcgis.com/x/HistoricSites/FeatureServer",
}


def _search_by(table):
    asked = []

    async def search(q, limit):
        asked.append(q)
        return [
            item for word, item in table.items() if f"({word})" in q
        ]

    return asked, search


class TestTopicSynonym:
    def test_alternatives(self):
        alt = ExamplePlugin._topic_alternatives
        assert alt("landmarks") == ["historic"]
        assert alt("Landmarks") == ["historic"]
        assert alt("city landmarks") == ["city historic"]
        assert alt("historic landmarks") == ["historic"]
        assert alt("parks") == []

    @pytest.mark.asyncio
    async def test_a_topic_with_no_hits_is_searched_by_its_synonym(
        self, plugin
    ):
        asked, plugin._run_search = _search_by({"historic": HISTORIC})
        result = await plugin.execute_tool(
            "find_gis_content", {"topic": "landmarks"}
        )
        assert result.success, result.error_message
        s = result.structured_content
        assert [i["title"] for i in s["items"]] == ["Historic Sites"]
        assert s["caveats"][0]["code"] == "topic_synonym"
        assert "'landmarks'" in s["caveats"][0]["message"]
        assert "'historic'" in s["caveats"][0]["message"]
        assert _text(result).startswith("**NOTE:** Nothing is catalogued")

    @pytest.mark.asyncio
    async def test_a_topic_with_hits_of_its_own_keeps_them_first(
        self, plugin
    ):
        # Its own hits lead; the layers under the related term follow,
        # and the answer says which those are. ("right of way" found
        # one land-use plan of its own and not the easements layer.)
        own = {**HISTORIC, "id": "d" * 32, "title": "Landmark Trees"}
        asked, plugin._run_search = _search_by(
            {"landmarks": own, "historic": HISTORIC}
        )
        result = await plugin.execute_tool(
            "find_gis_content", {"topic": "landmarks"}
        )
        s = result.structured_content
        assert [i["title"] for i in s["items"]] == [
            "Landmark Trees",
            "Historic Sites",
        ]
        codes = [c["code"] for c in s["caveats"]]
        assert "topic_synonym" not in codes
        (related,) = [
            c for c in s["caveats"] if c["code"] == "related_term_layers"
        ]
        assert "Historic Sites" in related["message"]
        assert "ALSO LISTED" in _text(result)

    @pytest.mark.asyncio
    async def test_a_topic_without_synonyms_costs_no_extra_search(
        self, plugin
    ):
        asked, plugin._run_search = _search_by({"parks": HISTORIC})
        await plugin.execute_tool("find_gis_content", {"topic": "parks"})
        assert len(asked) == 2  # gallery + org layers, as before

    @pytest.mark.asyncio
    async def test_when_the_synonym_finds_nothing_either(self, plugin):
        asked, plugin._run_search = _search_by({})
        plugin._field_name_fallback = AsyncMock(return_value=([], 0))
        result = await plugin.execute_tool(
            "find_gis_content", {"topic": "landmarks"}
        )
        assert result.success
        s = result.structured_content
        assert s["items"] == []
        assert "topic_synonym" not in [c["code"] for c in s["caveats"]]
        assert "landmarks" in _text(result)

    def test_a_deployment_can_add_its_own(self):
        class Local(ExamplePlugin):
            TOPIC_SYNONYMS = {
                **ExamplePlugin.TOPIC_SYNONYMS,
                "muni": ("municipality",),
            }

        assert Local._topic_alternatives("muni land") == [
            "municipality land"
        ]
        assert ExamplePlugin._topic_alternatives("muni land") == []
