"""Discovery answers that sent the model the wrong way.

Found reviewing Anchorage GIS on 2026-11-28, each reproduced on the
live server first:

  * a Survey123 submission form was listed as queryable, and every
    query on it failed with "This operation is not supported";
  * "snow plow routes" and "police beats" found nothing, though "plow"
    and "police" alone find the layers: the portal requires every word;
  * a field-name scan that hit its time limit threw away the matches
    it had already read;
  * the ambiguity warning fired whenever two queryable layers came
    back, which is nearly every search;
  * a one-row point lookup reported `total_count: null, complete:
    false`.
"""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from jsonschema import Draft202012Validator

from core.interfaces import ToolInputError
from tests.profile import ExampleConfig, ExamplePlugin

ITEM_SEARCH = ExamplePlugin.ITEM_SEARCH_OUTPUT_SCHEMA
ITEM_DETAILS = ExamplePlugin.ITEM_DETAILS_OUTPUT_SCHEMA
SVC = "https://services.arcgis.com/org123/arcgis/rest/services"
FORM_KEYWORDS = [
    "ArcGIS Server",
    "Feature Service",
    "FieldworkerView",
    "Public Data Collection",
    "Survey123",
    "View Service",
]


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


def _service(name, item_id, **over):
    item = {
        "id": item_id,
        "title": name,
        "type": "Feature Service",
        "url": f"{SVC}/{name}/FeatureServer",
    }
    item.update(over)
    return item


def _form(item_id="f" * 32):
    return _service(
        "Council Boundaries Review_form",
        item_id,
        typeKeywords=FORM_KEYWORDS,
    )


def _valid(schema, instance):
    errors = list(Draft202012Validator(schema).iter_errors(instance))
    assert not errors, [e.message for e in errors]


class TestSurveyFormsAreNotQueryable:
    def test_form_is_listed_as_not_queryable(self, plugin):
        assert plugin._item_record(_form())["queryable"] is False
        assert plugin._item_record(_service("Parks", "1" * 32))[
            "queryable"
        ]

    def test_other_survey123_views_stay_queryable(self, plugin):
        # A results (stakeholder) view carries Survey123 but not
        # FieldworkerView, and it does allow queries.
        results = _service(
            "Review_results",
            "2" * 32,
            typeKeywords=["Survey123", "StakeholderView", "View Service"],
        )
        assert plugin._item_record(results)["queryable"] is True

    @pytest.mark.asyncio
    async def test_search_puts_the_form_under_other(self, plugin):
        plugin._run_search = AsyncMock(
            side_effect=[[], [_service("Councils", "1" * 32), _form()]]
        )
        text, structured = await plugin._find_gis_content(
            {"topic": "council"}
        )
        _valid(ITEM_SEARCH, structured)
        assert structured["summary"] == {"returned": 2, "queryable": 1}
        assert text.index("#### OTHER") < text.index("Review_form")
        codes = [c["code"] for c in structured["caveats"]]
        assert "multiple_queryable_layers" not in codes
        assert "non_queryable_items" in codes

    def test_details_say_why(self, plugin):
        text = plugin._format_details(_form())
        assert "submission form" in text
        assert "this is a queryable layer" not in text
        structured = plugin._item_details_record(_form())
        _valid(ITEM_DETAILS, structured)
        (caveat,) = structured["caveats"]
        assert caveat["code"] == "not_queryable"
        assert "submission form" in caveat["message"]

    @pytest.mark.asyncio
    async def test_query_is_refused_before_any_request(self, plugin):
        plugin.get_dataset = AsyncMock(return_value=_form())
        plugin._send = AsyncMock()
        with pytest.raises(ToolInputError, match="submission form"):
            await plugin.query_data("f" * 32)
        with pytest.raises(ToolInputError, match="submission form"):
            await plugin._resolve_layer_url("f" * 32)
        plugin._send.assert_not_called()

    def test_unmarked_service_without_query_is_explained(self, plugin):
        msg = plugin._rewrite_arcgis_error(
            "", ["This operation is not supported."], resource_id="a" * 32
        )
        assert "does not allow queries" in msg
        assert "find_gis_content" in msg


class TestAnyWordRetry:
    @staticmethod
    def _wire(plugin, by_word):
        """Search answers only an any-word query; ``by_word`` maps a
        word to the items it finds."""
        queries = []

        async def run_search(q, limit, sort_field="relevance"):
            queries.append(q)
            if sort_field != "relevance":
                return []
            clause = q.rsplit("AND", 1)[-1]
            if " OR " not in clause or "type:" in clause:
                return []
            if "group:" in q:
                return []
            found = []
            for word, items in by_word.items():
                if word in clause:
                    found += [i for i in items if i not in found]
            return found

        plugin._run_search = run_search
        plugin._get_meta_json = AsyncMock(side_effect=RuntimeError("x"))
        return queries

    @pytest.mark.asyncio
    async def test_all_words_miss_then_any_word_finds(self, plugin):
        routes = _service("SnowRoutes_PublicView", "1" * 32)
        queries = self._wire(plugin, {"plow": [routes]})
        text, structured = await plugin._find_gis_content(
            {"topic": "snow plow routes"}
        )
        _valid(ITEM_SEARCH, structured)
        assert any("(snow OR plow OR routes)" in q for q in queries)
        (item,) = structured["items"]
        assert item["item_id"] == "1" * 32
        first = structured["caveats"][0]
        assert first["code"] == "matched_any_word"
        assert "snow, plow, routes" in first["message"]
        assert "PARTIAL MATCH" in text
        assert "No Municipality of Anchorage GIS content" not in text

    @pytest.mark.asyncio
    async def test_single_word_topic_is_not_retried(self, plugin):
        queries = self._wire(plugin, {"plow": [_service("X", "1" * 32)]})
        _, structured = await plugin._find_gis_content({"topic": "plows"})
        assert structured["caveats"][0]["code"] == "no_results"
        assert not any(" OR plow" in q for q in queries)

    @pytest.mark.asyncio
    async def test_nothing_for_any_word_is_still_no_results(self, plugin):
        self._wire(plugin, {})
        text, structured = await plugin._find_gis_content(
            {"topic": "police beats"}
        )
        _valid(ITEM_SEARCH, structured)
        assert structured["items"] == []
        assert structured["caveats"][0]["code"] == "no_results"
        assert text.startswith("No Municipality of Anchorage GIS content")

    @pytest.mark.asyncio
    async def test_field_match_wins_over_any_word(self, plugin):
        streets = _service("Streets", "2" * 32)
        junk = _service("City_Limits", "3" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            if sort_field == "numViews":
                return [streets]
            return [junk] if "(speed OR limit)" in q else []

        async def meta(url, validate=None):
            if url.endswith("/0"):
                return {
                    "name": "Streets",
                    "fields": [{"name": "SPEED_LIMIT", "alias": "Speed"}],
                }
            return {"layers": [{"id": 0}]}

        plugin._run_search = run_search
        plugin._get_meta_json = meta
        _, structured = await plugin._find_gis_content(
            {"topic": "speed limit"}
        )
        (item,) = structured["items"]
        assert item["item_id"] == "2" * 32
        assert structured["caveats"][0]["code"] == "matched_by_field_name"

    @pytest.mark.asyncio
    async def test_failed_retry_is_not_an_error(self, plugin):
        calls = {"n": 0}

        async def run_search(q, limit, sort_field="relevance"):
            calls["n"] += 1
            if calls["n"] > 2:
                raise RuntimeError("portal down")
            return []

        plugin._run_search = run_search
        _, structured = await plugin._find_gis_content(
            {"topic": "snow plow"}
        )
        assert structured["caveats"][0]["code"] == "no_results"

    def test_words(self):
        words = ExamplePlugin._relaxed_topic_words
        assert words("snow plow routes") == ["snow", "plow", "routes"]
        assert words("parks OR trails") == ["parks", "trails"]
        assert words("the parks") == []
        assert words("parks") == []
        assert words("(a) b") == []


class TestFallbackKeepsWhatItRead:
    @pytest.mark.asyncio
    async def test_timeout_returns_layers_already_read(self, plugin):
        fast = _service("Streets", "1" * 32)
        slow = _service("Slow", "2" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            return [fast, slow] if sort_field == "numViews" else []

        async def meta(url, validate=None):
            if "Slow" in url:
                await asyncio.sleep(5)
            if url.endswith("/0"):
                return {
                    "name": "Streets",
                    "fields": [{"name": "SPEED_LIMIT", "alias": "Speed"}],
                }
            return {"layers": [{"id": 0}]}

        plugin._run_search = run_search
        plugin._get_meta_json = meta
        plugin.FIELD_FALLBACK_TIMEOUT_S = 0.2
        hits, inspected = await plugin._field_name_fallback(
            "speed limit", 8
        )
        assert [h["item"]["id"] for h in hits] == ["1" * 32]
        assert inspected == 1

    @pytest.mark.asyncio
    async def test_timeout_with_nothing_read_is_empty(self, plugin):
        async def run_search(q, limit, sort_field="relevance"):
            await asyncio.sleep(5)
            return []

        plugin._run_search = run_search
        plugin.FIELD_FALLBACK_TIMEOUT_S = 0.1
        assert await plugin._field_name_fallback("speed limit", 8) == (
            [],
            0,
        )


class TestAmbiguityOnlyForCompetingLayers:
    def test_counts_titles_that_carry_a_topic_word(self):
        count = ExamplePlugin._competing_layer_count
        titles = ["ParksRec_Trails_Merged", "NordicTrails", "Soils_2019"]
        assert count(titles, "trails") == 2
        assert count(["Survey_Benchmarks", "USDA_SOILS"], "survey") == 1
        assert count(["CommunityCouncil_Links"], "community council") == 1
        # No topic (an unfiltered listing): every layer counts.
        assert count(titles, None) == 3
        assert count(titles, "") == 3

    @pytest.mark.asyncio
    async def test_incidental_matches_do_not_warn(self, plugin):
        plugin._run_search = AsyncMock(
            side_effect=[
                [],
                [
                    _service("Survey_Benchmarks", "1" * 32),
                    _service("USDA_SOILS_2019", "2" * 32),
                    _service("CensusBlock_Population", "3" * 32),
                ],
            ]
        )
        text, structured = await plugin._find_gis_content(
            {"topic": "survey"}
        )
        assert "AMBIGUITY WARNING" not in text
        assert structured["summary"]["queryable"] == 3
        assert "multiple_queryable_layers" not in [
            c["code"] for c in structured["caveats"]
        ]

    @pytest.mark.asyncio
    async def test_search_spatial_layers_warns_for_real_rivals(
        self, plugin
    ):
        plugin._run_search = AsyncMock(
            return_value=[
                _service("ParksRec_Trails_Merged", "1" * 32),
                _service("ADNR_USFS_Trails_Hosted", "2" * 32),
                _service("Trailheads", "3" * 32),
                _service("Parks", "4" * 32),
            ]
        )
        text, structured = await plugin._search_spatial_layers(
            "trails", "all", 8
        )
        assert "AMBIGUITY WARNING" in text
        codes = {c["code"]: c for c in structured["caveats"]}
        assert codes["multiple_queryable_layers"]["count"] == 3


class TestWholeSpatialPageIsComplete:
    LAYER = f"{SVC}/Councils/FeatureServer/0"

    @pytest.fixture
    def wired(self, plugin):
        plugin.client = Mock()
        plugin.ARCGIS_RETRY_BACKOFF_S = 0
        plugin.get_dataset = AsyncMock(
            return_value={"url": self.LAYER, "type": "Feature Service"}
        )
        plugin._safe_layer_meta = AsyncMock(return_value={})
        plugin._get_meta_json = AsyncMock(
            return_value={"geometryType": "esriGeometryPolygon"}
        )
        return plugin

    @staticmethod
    def _resp(n, exceeded=False):
        resp = Mock()
        resp.status_code = 200
        resp.raise_for_status = Mock()
        resp.json = Mock(
            return_value={
                "features": [
                    {"attributes": {"OBJECTID": i}} for i in range(n)
                ],
                "exceededTransferLimit": exceeded,
            }
        )
        return resp

    @pytest.mark.asyncio
    async def test_one_row_point_lookup(self, wired):
        wired._send = AsyncMock(side_effect=[self._resp(1)])
        result = await wired.execute_tool(
            "spatial_query_point",
            {"item_id": "a" * 32, "lon": -149.9, "lat": 61.2},
        )
        summary = result.structured_content["summary"]
        assert summary == {
            "returned": 1,
            "total_count": 1,
            "truncated": False,
            "complete": True,
        }
        assert wired._send.call_count == 1

    def test_cut_page_is_left_alone(self):
        structured = {
            "summary": {
                "returned": 3,
                "total_count": None,
                "truncated": True,
                "complete": False,
            }
        }
        ExamplePlugin._mark_whole_page(structured, {"limit_reached": True})
        assert structured["summary"]["total_count"] is None
        assert structured["summary"]["complete"] is False
        counted = {
            "summary": {
                "returned": 3,
                "total_count": 9,
                "truncated": True,
                "complete": False,
            }
        }
        ExamplePlugin._mark_whole_page(counted, {"total_count": 9})
        assert counted["summary"]["total_count"] == 9
        assert counted["summary"]["complete"] is False


class TestOneItemIsListedOnce:
    """Seen on the Alaska Geoportal 2026-11-28: its gallery groups hold
    Feature Services, so the layer search returned the same item and
    one layer was reported as two queryable layers."""

    @pytest.mark.asyncio
    async def test_item_in_gallery_and_layers(self, plugin):
        forest = _service("Forest_Operations", "1" * 32)
        app = _service("Forest App", "2" * 32, type="Web Experience")
        plugin._run_search = AsyncMock(
            side_effect=[[forest, app], [dict(forest)]]
        )
        text, structured = await plugin._find_gis_content(
            {"topic": "forest"}
        )
        _valid(ITEM_SEARCH, structured)
        assert structured["summary"] == {"returned": 2, "queryable": 1}
        ids = [i["item_id"] for i in structured["items"]]
        assert sorted(ids) == ["1" * 32, "2" * 32]
        by_id = {i["item_id"]: i for i in structured["items"]}
        assert by_id["1" * 32]["source"] == "layers"
        assert text.count("**Forest_Operations**") == 1
        assert "AMBIGUITY WARNING" not in text
        assert "multiple_queryable_layers" not in [
            c["code"] for c in structured["caveats"]
        ]
