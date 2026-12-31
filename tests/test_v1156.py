"""v1.15.6: search_spatial_layers says a subject is not published also
when it lists layers that share one word with the query.

"police beat" found no layer with both words, listed the police
facilities layer for its title, and gave no note; "beats" alone, which
lists nothing, gave it, and so did find_gis_content for the same words
(log review 2026-12-30).
"""

from unittest.mock import AsyncMock

import pytest

from tests.test_v1120 import (  # noqa: F401  (fixture)
    ITEM_SEARCH,
    NOT_HERE,
    _codes,
    _service,
    _valid,
    _wire_search,
    signals,
)

ALSO = {"code": "title_word_layers", "count": 1, "message": "Also: Streets."}


@pytest.mark.asyncio
async def test_the_note_comes_with_layers_sharing_one_word(signals):  # noqa: F811
    _wire_search(signals, {})
    streets = _service("Traffic_Counts", "1" * 32)
    signals._extra_layers = AsyncMock(return_value=([streets], [ALSO]))
    text, structured = await signals._search_spatial_layers(
        "traffic signals", "all", 10
    )
    _valid(ITEM_SEARCH, structured)
    assert _codes(structured)[:2] == ["not_published", "title_word_layers"]
    assert f"> **NOT PUBLISHED:** {NOT_HERE}" in text
    assert text.index("NOT PUBLISHED") < text.index("ALSO LISTED")
    assert len(structured["items"]) == 1


@pytest.mark.asyncio
async def test_a_layer_with_all_the_words_drops_the_note(signals):  # noqa: F811
    layer = _service("Traffic_Signals", "2" * 32)
    signals._search_org_layers = AsyncMock(return_value=[layer])
    signals._extra_layers = AsyncMock(return_value=([], []))
    text, structured = await signals._search_spatial_layers(
        "traffic signals", "all", 10
    )
    assert "not_published" not in _codes(structured)
    assert "NOT PUBLISHED" not in text


@pytest.mark.asyncio
async def test_other_queries_with_extra_layers_get_no_note(signals):  # noqa: F811
    _wire_search(signals, {})
    streets = _service("Streets", "1" * 32)
    signals._extra_layers = AsyncMock(return_value=([streets], [ALSO]))
    text, structured = await signals._search_spatial_layers(
        "street owners", "all", 10
    )
    assert _codes(structured)[0] == "title_word_layers"
    assert "NOT PUBLISHED" not in text
