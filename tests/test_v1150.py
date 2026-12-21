"""1.15.0: three more speed findings from the 2026-12-21 review.

* _paged_geojson_fetch asked for one page after another: four pages
  took 1.24 s in turn and 0.34-0.44 s together.
* A topic with a synonym ran the portal searches twice: once to see
  whether the topic finds anything, then again for the answer.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from tests.profile import ExampleConfig, ExamplePlugin

LAYER = "https://services.arcgis.com/org123/arcgis/rest/services/X/FeatureServer/0"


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


class Layer:
    """A layer of ``total`` features that pages as ArcGIS does.

    ``cap`` is its maxRecordCount; ``short_at`` maps an offset to a
    smaller page the server cuts there (a response-size limit), which
    it flags with exceededTransferLimit.
    """

    def __init__(self, total, cap=1000, short_at=None):
        self.total, self.cap = total, cap
        self.short_at = short_at or {}
        self.asked = []
        self.active = self.peak = 0

    async def __call__(self, url, method="get", params=None, data=None):
        sent = params or data
        at = int(sent["resultOffset"])
        count = int(sent["resultRecordCount"])
        self.asked.append((at, count))
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0.01)
        self.active -= 1
        n = min(count, self.cap, self.short_at.get(at, self.cap))
        end = min(at + n, self.total)
        out = {
            "features": [
                {"type": "Feature", "id": i, "geometry": None, "properties": {}}
                for i in range(at, end)
            ]
        }
        if end < self.total:
            out["exceededTransferLimit"] = True
        return out


async def _fetch(plugin, layer, limit, **kw):
    plugin._request_json_with_retry = AsyncMock(side_effect=layer.__call__)
    got = await plugin._paged_geojson_fetch(LAYER, "1=1", "*", limit, **kw)
    return [f["id"] for f in got]


class TestPagesFetchedTogether:
    @pytest.mark.asyncio
    async def test_every_feature_once_and_in_order(self, plugin):
        layer = Layer(4300)
        assert await _fetch(plugin, layer, 5000) == list(range(4300))
        assert layer.asked[0] == (0, 1000)
        assert sorted(layer.asked[1:5]) == [
            (1000, 1000), (2000, 1000), (3000, 1000), (4000, 1000),
        ]
        assert layer.peak == 4

    @pytest.mark.asyncio
    async def test_one_page_costs_one_request(self, plugin):
        layer = Layer(40)
        assert await _fetch(plugin, layer, 5000) == list(range(40))
        assert layer.asked == [(0, 1000)]

    @pytest.mark.asyncio
    async def test_the_limit_is_exact_and_not_asked_past(self, plugin):
        layer = Layer(9000)
        assert await _fetch(plugin, layer, 2500) == list(range(2500))
        assert sorted(layer.asked) == [(0, 1000), (1000, 1000), (2000, 500)]

    @pytest.mark.asyncio
    async def test_a_low_record_cap_sets_the_step(self, plugin):
        layer = Layer(1700, cap=500)
        assert await _fetch(plugin, layer, 5000) == list(range(1700))
        assert layer.asked[0] == (0, 1000)
        assert {count for _, count in layer.asked[1:]} == {500}

    @pytest.mark.asyncio
    async def test_a_page_cut_short_midway_loses_nothing(self, plugin):
        """The page at 1000 comes back with 300 features: the answers
        for 2000 and beyond are for the wrong offsets and are dropped."""
        layer = Layer(4300, short_at={1000: 300})
        assert await _fetch(plugin, layer, 5000) == list(range(4300))
        # After the short page the rest is fetched one page at a time.
        after = layer.asked[5:]
        assert after[0] == (1300, 1000)
        assert [at for at, _ in after] == sorted(at for at, _ in after)

    @pytest.mark.asyncio
    async def test_one_at_a_time_when_asked(self, plugin):
        plugin.PAGE_CONCURRENCY = 1
        layer = Layer(3200)
        assert await _fetch(plugin, layer, 5000) == list(range(3200))
        assert layer.peak == 1
        assert [at for at, _ in layer.asked] == [0, 1000, 2000, 3000]

    @pytest.mark.asyncio
    async def test_post_pages_carry_the_extra_params(self, plugin):
        layer = Layer(2100)
        got = await _fetch(
            plugin, layer, 5000, extra_params={"geometry": "g"}, method="post"
        )
        assert got == list(range(2100))
        for call in plugin._request_json_with_retry.call_args_list:
            assert call.kwargs["method"] == "post"
            assert call.kwargs["data"]["geometry"] == "g"

    @pytest.mark.asyncio
    async def test_a_failing_page_fails_the_fetch(self, plugin):
        async def answer(url, method="get", params=None, data=None):
            if params["resultOffset"] == "2000":
                raise RuntimeError("Feature Service query failed: boom")
            return await Layer(9000)(url, method, params, data)

        plugin._request_json_with_retry = AsyncMock(side_effect=answer)
        with pytest.raises(RuntimeError, match="boom"):
            await plugin._paged_geojson_fetch(LAYER, "1=1", "*", 5000)


# ── a topic with a synonym searches once ──────────────────────────────


class SynonymPlugin(ExamplePlugin):
    TOPIC_SYNONYMS = {"plat": ("subdivisions",), "plats": ("subdivisions",)}


def _service(name, item_id):
    return {
        "id": item_id,
        "title": name,
        "type": "Feature Service",
        "url": f"https://services.arcgis.com/org123/arcgis/rest/services/{name}/FeatureServer",
    }


def _synonym_plugin(by_term):
    config = {
        "portal_base_url": "https://example.maps.arcgis.com/sharing/rest",
        "gallery_group_id": "abc123",
        "org_id": "org123",
        "city_name": "Municipality of Anchorage",
        "gallery_url": "https://example.com/gallery",
        "timeout": 30,
    }
    p = SynonymPlugin(config)
    p.plugin_config = ExampleConfig(**config)
    asked = []

    async def run_search(q, limit, sort_field="relevance"):
        asked.append((q, limit, sort_field))
        if "group:" in q or "title:(" in q:
            return []
        for term, items in by_term.items():
            if q.rstrip(") ").endswith(term) or f"({term})" in q:
                return list(items)
        return []

    p._run_search = run_search
    p._get_meta_json = AsyncMock(side_effect=RuntimeError("x"))
    return p, asked


class TestSynonymTopicSearchesOnce:
    @pytest.mark.asyncio
    async def test_a_topic_that_finds_something_is_not_searched_twice(self):
        plats = _service("Plat_Index", "1" * 32)
        subs = _service("Subdivisions", "2" * 32)
        plugin, asked = _synonym_plugin({"plats": [plats], "subdivisions": [subs]})
        _, structured = await plugin._find_gis_content({"topic": "plats"})
        queries = [(q, sort) for q, _, sort in asked]
        assert len(queries) == len(set(queries)), queries
        titles = [i["title"] for i in structured["items"]]
        assert titles[0] == "Plat_Index" and "Subdivisions" in titles

    @pytest.mark.asyncio
    async def test_the_synonym_is_not_searched_twice_either(self):
        subs = _service("Subdivisions", "2" * 32)
        plugin, asked = _synonym_plugin({"subdivisions": [subs]})
        text, structured = await plugin._find_gis_content({"topic": "plats"})
        queries = [(q, sort) for q, _, sort in asked]
        assert len(queries) == len(set(queries)), queries
        assert structured["caveats"][0]["code"] == "topic_synonym"
        assert [i["title"] for i in structured["items"]] == ["Subdivisions"]
        assert "Nothing is catalogued under 'plats'" in text

    @pytest.mark.asyncio
    async def test_a_failed_search_still_falls_through(self):
        plugin, _ = _synonym_plugin({})
        plugin._run_search = AsyncMock(side_effect=RuntimeError("portal down"))
        with pytest.raises(Exception, match="portal down"):
            await plugin._find_gis_content({"topic": "plats"})
