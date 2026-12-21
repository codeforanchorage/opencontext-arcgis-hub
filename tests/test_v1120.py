"""Findings from the 2026-12-21 read of five days of Anchorage GIS logs.

* get_layer_schema read layer 0 of a schools service (points, then
  attendance-area layers) and of the streets service and named neither
  service's other layers, though the data tools do.
* "traffic signals" was searched again: eleven items sharing one word
  came back, then "signal" found nothing. The portal publishes no such
  layer, and nothing said so.
"""

from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from tests.profile import ExampleConfig, ExamplePlugin

ITEM = "a" * 32
SVC = "https://services.arcgis.com/org123/arcgis/rest/services"
SERVICE = f"{SVC}/Schools/FeatureServer"
ITEM_SEARCH = ExamplePlugin.ITEM_SEARCH_OUTPUT_SCHEMA
LAYER_SCHEMA = ExamplePlugin.LAYER_SCHEMA_OUTPUT_SCHEMA
NOT_HERE = "No traffic signal layer is published here."


class SignalsPlugin(ExamplePlugin):
    TOPICS_NOT_PUBLISHED = {"signal": NOT_HERE, "police beat": "No beats."}


def _make(cls):
    config = {
        "portal_base_url": "https://example.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "abc123",
        "org_id": "org123",
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.com/gallery",
        "timeout": 30,
    }
    p = cls(config)
    p.plugin_config = ExampleConfig(**config)
    return p


@pytest.fixture
def plugin():
    return _make(ExamplePlugin)


@pytest.fixture
def signals():
    return _make(SignalsPlugin)


def _valid(schema, instance):
    errors = list(Draft202012Validator(schema).iter_errors(instance))
    assert not errors, [e.message for e in errors]


def _codes(structured):
    return [c["code"] for c in structured["caveats"]]


# ── get_layer_schema names the service's other layers ─────────────────

LAYER = {
    "name": "ASD Schools",
    "geometryType": "esriGeometryPoint",
    "maxRecordCount": 1000,
    "fields": [
        {"name": "ObjectID", "type": "esriFieldTypeOID"},
        {"name": "School_Name", "type": "esriFieldTypeString"},
    ],
}
ROOT = {
    "layers": [
        {"id": 0, "name": "ASD Schools"},
        {"id": 1, "name": "Elementary Attendance"},
        {"id": 2, "name": "Middle Attendance"},
    ]
}


def _wire_schema(plugin, root=ROOT, root_fails=False):
    plugin.get_dataset = AsyncMock(
        return_value={"id": ITEM, "title": "Schools", "url": SERVICE}
    )

    async def meta(url, validate=None):
        if url.rstrip("/").endswith("FeatureServer"):
            if root_fails:
                raise RuntimeError("root unavailable")
            return root
        return LAYER

    plugin._get_meta_json = meta


class TestSchemaOtherLayers:
    @pytest.mark.asyncio
    async def test_default_layer_of_a_multi_layer_service(self, plugin):
        _wire_schema(plugin)
        text, structured = await plugin._get_layer_schema({"item_id": ITEM})
        _valid(LAYER_SCHEMA, structured)
        first = structured["caveats"][0]
        assert first["code"] == "other_layers"
        assert first["count"] == 2
        assert "layer 0 (ASD Schools) ONLY" in first["message"]
        assert "1 (Elementary Attendance), 2 (Middle Attendance)" in (
            first["message"]
        )
        assert "layer_index=<n>" in first["message"]
        assert text.startswith("**NOTE:** This service holds 3 layers")
        assert "## Schema: Schools" in text

    @pytest.mark.asyncio
    async def test_a_chosen_layer_gets_no_note(self, plugin):
        _wire_schema(plugin)
        text, structured = await plugin._get_layer_schema(
            {"item_id": ITEM, "layer_index": 1}
        )
        assert "other_layers" not in _codes(structured)
        assert text.startswith("## Schema")

    @pytest.mark.asyncio
    async def test_a_url_that_names_its_layer_gets_no_note(self, plugin):
        _wire_schema(plugin)
        _, structured = await plugin._get_layer_schema(
            {"service_url": f"{SERVICE}/0"}
        )
        assert "other_layers" not in _codes(structured)

    @pytest.mark.asyncio
    async def test_a_service_url_without_a_layer_gets_the_note(self, plugin):
        _wire_schema(plugin)
        _, structured = await plugin._get_layer_schema(
            {"service_url": SERVICE}
        )
        assert structured["caveats"][0]["code"] == "other_layers"

    @pytest.mark.asyncio
    async def test_one_layer_service_gets_no_note(self, plugin):
        _wire_schema(plugin, root={"layers": [{"id": 0, "name": "Only"}]})
        _, structured = await plugin._get_layer_schema({"item_id": ITEM})
        assert structured["caveats"] == []

    @pytest.mark.asyncio
    async def test_tables_count_as_other_layers(self, plugin):
        _wire_schema(
            plugin,
            root={
                "layers": [{"id": 0, "name": "Sites"}],
                "tables": [{"id": 1, "name": "Visits"}],
            },
        )
        _, structured = await plugin._get_layer_schema({"item_id": ITEM})
        assert "1 (Visits)" in structured["caveats"][0]["message"]

    @pytest.mark.asyncio
    async def test_unreadable_service_root_still_answers(self, plugin):
        _wire_schema(plugin, root_fails=True)
        text, structured = await plugin._get_layer_schema({"item_id": ITEM})
        assert structured["caveats"] == []
        assert len(structured["fields"]) == 2
        assert text.startswith("## Schema")

    @pytest.mark.asyncio
    async def test_note_comes_with_a_keyword_that_matches_nothing(
        self, plugin
    ):
        _wire_schema(plugin)
        text, structured = await plugin._get_layer_schema(
            {"item_id": ITEM, "keyword": "boundary"}
        )
        _valid(LAYER_SCHEMA, structured)
        assert _codes(structured) == ["other_layers", "no_matching_fields"]
        assert "1 (Elementary Attendance)" in text

    @pytest.mark.asyncio
    async def test_note_comes_first_with_a_keyword_filter(self, plugin):
        _wire_schema(plugin)
        _, structured = await plugin._get_layer_schema(
            {"item_id": ITEM, "keyword": "school"}
        )
        assert _codes(structured) == ["other_layers", "fields_filtered"]


# ── topics the portal is known not to publish ─────────────────────────


def _service(name, item_id):
    return {
        "id": item_id,
        "title": name,
        "type": "Feature Service",
        "url": f"{SVC}/{name}/FeatureServer",
    }


def _wire_search(plugin, by_word):
    """Search answers only an any-word query; ``by_word`` maps a word
    to the items it finds."""

    async def run_search(q, limit, sort_field="relevance"):
        if sort_field != "relevance" or "group:" in q:
            return []
        clause = q.rsplit("AND", 1)[-1]
        if " OR " not in clause or "type:" in clause:
            return []
        found = []
        for word, items in by_word.items():
            if word in clause:
                found += [i for i in items if i not in found]
        return found

    plugin._run_search = run_search
    plugin._get_meta_json = AsyncMock(side_effect=RuntimeError("x"))


class TestNotPublished:
    @pytest.mark.parametrize(
        "topic, expected",
        [
            ("traffic signals", NOT_HERE),
            ("signal", NOT_HERE),
            ("Signals", NOT_HERE),
            ("police beats", "No beats."),
            ("beat", None),
            ("police", None),
            ("parks", None),
            ("", None),
        ],
    )
    def test_a_key_matches_a_topic_with_all_its_words(self, topic, expected):
        caveat = SignalsPlugin._not_published_caveat(topic)
        assert (caveat or {}).get("message") == expected
        if caveat:
            assert caveat["code"] == "not_published"

    def test_the_base_class_lists_nothing(self):
        assert ExamplePlugin._not_published_caveat("traffic signals") is None

    @pytest.mark.asyncio
    async def test_nothing_found_says_not_published(self, signals):
        _wire_search(signals, {})
        text, structured = await signals._find_gis_content({"topic": "signal"})
        _valid(ITEM_SEARCH, structured)
        assert _codes(structured) == ["no_results", "not_published"]
        assert NOT_HERE in text
        assert "retry with a broader" not in text.lower()

    @pytest.mark.asyncio
    async def test_partial_match_says_not_published_first(self, signals):
        streets = _service("Streets", "1" * 32)
        _wire_search(signals, {"traffic": [streets]})
        text, structured = await signals._find_gis_content(
            {"topic": "traffic signals"}
        )
        _valid(ITEM_SEARCH, structured)
        assert _codes(structured)[:2] == ["not_published", "matched_any_word"]
        assert f"**NOT PUBLISHED:** {NOT_HERE}" in text
        assert "ALSO LISTED:** " + NOT_HERE not in text
        assert len(structured["items"]) == 1

    @pytest.mark.asyncio
    async def test_a_full_match_drops_the_note(self, signals):
        """A layer published later is found, and the note goes away."""
        layer = _service("Traffic_Signals", "2" * 32)

        async def run_search(q, limit, sort_field="relevance"):
            if sort_field != "relevance" or "group:" in q:
                return []
            return [layer]

        signals._run_search = run_search
        signals._get_meta_json = AsyncMock(side_effect=RuntimeError("x"))
        text, structured = await signals._find_gis_content(
            {"topic": "traffic signals"}
        )
        assert "not_published" not in _codes(structured)
        assert "NOT PUBLISHED" not in text
        assert structured["items"][0]["item_id"] == "2" * 32

    @pytest.mark.asyncio
    async def test_other_topics_keep_the_retry_advice(self, signals):
        _wire_search(signals, {})
        text, structured = await signals._find_gis_content({"topic": "plows"})
        assert _codes(structured) == ["no_results"]
        assert "retry with a broader" in text.lower()

    @pytest.mark.asyncio
    async def test_search_spatial_layers_says_it_too(self, signals):
        _wire_search(signals, {})
        text, structured = await signals._search_spatial_layers(
            "signals", "all", 10
        )
        _valid(ITEM_SEARCH, structured)
        assert _codes(structured) == ["no_results", "not_published"]
        assert NOT_HERE in text


# ── 1.13.0: items the portal matched on text inside them ──────────────
#
# "schools" listed a camping-restrictions layer and a 2016 land use plan
# between the school layers: the portal matches descriptions and layer
# names, which the caller never sees.


def _item(name, item_id, tags=(), snippet=None, type_="Feature Service"):
    item = _service(name, item_id)
    item.update(tags=list(tags), snippet=snippet, type=type_)
    return item


SCHOOLS = _item("AnchorageSchoolDistrict_Hosted", "1" * 32, ["ASD"])
CAMPING = _item("AO2025-74_S2_CampingRestrictions", "2" * 32, ["APD", "Camp"])
ROUTES = _item("ASD_SafeRoutes_2019", "3" * 32, snippet="Safe Routes To School")
PLAN = _item("Land_Use_Plan_Map_fs", "4" * 32, ["Planning"])
TAGGED = _item("Explorers Map", "5" * 32, ["High School project"], type_="Web Map")


def _wire_direct(plugin, layers, gallery=()):
    async def run_search(q, limit, sort_field="relevance"):
        if "title:(" in q:
            return []
        return list(gallery) if "group:" in q else list(layers)

    plugin._run_search = run_search
    plugin._get_meta_json = AsyncMock(side_effect=RuntimeError("x"))


class TestMatchedInsideItem:
    def test_split_looks_at_title_tags_and_summary(self):
        shown, hidden = ExamplePlugin._split_by_topic(
            "schools", [SCHOOLS, CAMPING, ROUTES, PLAN, TAGGED]
        )
        assert [i["title"] for i in shown] == [
            "AnchorageSchoolDistrict_Hosted",
            "ASD_SafeRoutes_2019",
            "Explorers Map",
        ]
        assert [i["title"] for i in hidden] == [
            "AO2025-74_S2_CampingRestrictions",
            "Land_Use_Plan_Map_fs",
        ]

    def test_a_topic_with_no_usable_word_hides_nothing(self):
        shown, hidden = ExamplePlugin._split_by_topic("a", [CAMPING, PLAN])
        assert (len(shown), hidden) == (2, [])

    def test_sparse_items_do_not_break_the_split(self):
        bare = {"id": "9" * 32, "title": None, "tags": None, "snippet": None}
        assert ExamplePlugin._split_by_topic("parks", [bare]) == ([], [bare])

    @pytest.mark.asyncio
    async def test_find_gis_content_lists_hidden_matches_after(self, plugin):
        _wire_direct(plugin, [SCHOOLS, CAMPING, ROUTES, PLAN])
        text, structured = await plugin._find_gis_content({"topic": "schools"})
        _valid(ITEM_SEARCH, structured)
        assert [i["title"] for i in structured["items"]] == [
            "AnchorageSchoolDistrict_Hosted",
            "ASD_SafeRoutes_2019",
            "AO2025-74_S2_CampingRestrictions",
            "Land_Use_Plan_Map_fs",
        ]
        caveat = structured["caveats"][0]
        assert caveat["code"] == "matched_inside_item"
        assert caveat["count"] == 2
        assert "2 of the 4 matches" in caveat["message"]
        assert (
            "AO2025-74_S2_CampingRestrictions; Land_Use_Plan_Map_fs"
            in caveat["message"]
        )
        assert "> **WEAKER MATCHES:**" in text
        assert text.index("ASD_SafeRoutes_2019**") < text.index(
            "AO2025-74_S2_CampingRestrictions**"
        )

    @pytest.mark.asyncio
    async def test_gallery_items_are_split_too(self, plugin):
        viewer = _item("Parks App", "6" * 32, type_="Web Mapping Application")
        _wire_direct(plugin, [SCHOOLS], gallery=[viewer])
        _, structured = await plugin._find_gis_content({"topic": "schools"})
        caveat = structured["caveats"][0]
        assert caveat["code"] == "matched_inside_item"
        assert "1 of the 2 matches" in caveat["message"]
        assert "Parks App" in caveat["message"]

    @pytest.mark.asyncio
    async def test_no_note_when_every_item_shows_the_topic(self, plugin):
        _wire_direct(plugin, [SCHOOLS, ROUTES])
        text, structured = await plugin._find_gis_content({"topic": "schools"})
        assert "matched_inside_item" not in _codes(structured)
        assert "WEAKER MATCHES" not in text

    @pytest.mark.asyncio
    async def test_no_note_when_no_item_shows_the_topic(self, plugin):
        _wire_direct(plugin, [CAMPING, PLAN])
        text, structured = await plugin._find_gis_content({"topic": "schools"})
        assert "matched_inside_item" not in _codes(structured)
        assert [i["title"] for i in structured["items"]] == [
            "AO2025-74_S2_CampingRestrictions",
            "Land_Use_Plan_Map_fs",
        ]

    @pytest.mark.asyncio
    async def test_search_spatial_layers_does_the_same(self, plugin):
        _wire_direct(plugin, [CAMPING, SCHOOLS, PLAN])
        text, structured = await plugin._search_spatial_layers(
            "schools", "layers", 10
        )
        _valid(ITEM_SEARCH, structured)
        assert structured["items"][0]["title"] == (
            "AnchorageSchoolDistrict_Hosted"
        )
        assert structured["caveats"][0]["code"] == "matched_inside_item"
        assert "2 of the 3 matches" in structured["caveats"][0]["message"]
        assert "> **WEAKER MATCHES:**" in text
