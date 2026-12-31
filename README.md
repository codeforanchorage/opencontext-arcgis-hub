# opencontext-arcgis-hub

The GIS plugin shared by the OpenContext MCP servers that front an ArcGIS
Online organisation or Hub site. It is the part every such deployment has
in common:

- discovery of an organisation's gallery and layers (`find_gis_content`,
  `browse_gallery`, `search_spatial_layers`, `get_item_details`,
  `search_layers_by_field`)
- schema and values (`get_layer_schema`, `get_distinct_values`)
- attribute and spatial queries (`query_data`, `spatial_query_point`,
  `spatial_query_polygon`, with server-side buffers)
- polygon analytics (`aggregate_by_polygon`, `coverage_by_polygon`,
  `filter_by_polygon`, `find_features_spanning_classifications`)
- the plumbing under them: a tenant allowlist, WHERE-clause validation, a
  per-call time budget with bounded retry, a metadata cache, true-area
  correction for Web Mercator, and structured output for every tool.

It is a library, not a server. A deployment runs
[`opencontext-core`](https://github.com/codeforanchorage/opencontext-core)
and keeps a small subclass of `ArcGISHubPlugin` in its own repository.

Used by: Anchorage GIS (`anchorage-gis-mcp`) and the Alaska Geoportal
(`alaska-geoportal-mcp`).

## Using it in a deployment

Pin a tag in `requirements.txt` and `pyproject.toml`:

```
opencontext-arcgis-hub @ git+https://github.com/codeforanchorage/opencontext-arcgis-hub@v1.2.0
```

Then subclass in `plugins/<name>/plugin.py`:

```python
from arcgis_hub.plugin import ArcGISHubPlugin
from plugins.my_region.config_schema import MyRegionConfig


class MyRegionPlugin(ArcGISHubPlugin):
    plugin_name = "my_region"
    plugin_version = "1.0.0"
    CONFIG_CLASS = MyRegionConfig
    DISPLAY_NAME = "My Region GIS"
    REGION_NAME = "My Region"
    ONPREM_HOST_SUFFIXES = (".myregion.gov",)
```

The core's plugin loader picks the class defined in that module, so
importing the base there is safe.

`scripts/deploy.sh` in a deployment installs this package into the Lambda
zip beside `plugins/`; its dependencies (httpx, pydantic, pyclipper) must
be in the deployment's own `requirements.txt`, because the git packages
are installed with `--no-deps`.

### What a subclass can set

| Member | Purpose |
|---|---|
| `plugin_name`, `plugin_version`, `DISPLAY_NAME` | identity and log lines |
| `CONFIG_CLASS` | pydantic model for the plugin's config section; build it on `HubConfigBase` or `ArcGISHubPluginConfig` from `arcgis_hub.config_schema` |
| `REGION_NAME` | name used in coverage caveats (default: the configured `city_name`) |
| `ONPREM_HOST_SUFFIXES` | the organisation's own ArcGIS Server hosts, accepted by suffix |
| `TEXT` | region-specific wording; override entries with `{**ArcGISHubPlugin.TEXT, "key": "..."}` |
| `NATURAL_ID_FIELD_PRIORITY`, `PARCEL_INDICATOR_FIELDS` | field-name conventions of the region's layers |
| `EQUAL_AREA_METRE_WKIDS` | projections whose stored area is already square metres |
| `_region_coverage_pct(extent)` | share of the region a layer covers; `None` (the default) silences the coverage caveat |
| `_tool_definitions()`, `_execute_extra_tool()`, `TOOL_TITLES`, `TOOL_OUTPUT_SCHEMAS` | add tools of the deployment's own |
| `_query_result_banner(item_id)` | text put in front of `query_data` results for one layer |
| `_foreign_org_message()`, `_foreign_tenant_message()` | refusal wording for other tenants |
| `_explain_unresolved_error()` | explain an ArcGIS error the generic cases do not cover |

Config may give one `gallery_group_id` or a list of `gallery_group_ids`,
and optional `partner_orgs` (other ArcGIS organisations whose items and
hosts are also allowed). With no partners and one group, the portal
queries are exactly the single-organisation form.

## Changing shared behaviour

Change it here, not in a deployment:

1. Edit, add a test, push `main`, wait for CI to go green.
2. Bump `version` in `pyproject.toml` and `__version__` in
   `arcgis_hub/__init__.py`, tag `vX.Y.Z`, push the tag.
3. Move the pin in each deployment when it should pick the change up,
   run that deployment's tests and smoke script, deploy.

Nothing changes for any deployment until it moves its pin.

To work on this package and a deployment together:
`pip install -e ../opencontext-arcgis-hub` in the deployment's
environment.

## Development

```
pip install -e ".[dev]"
pytest -n auto
ruff check arcgis_hub tests
```

The suite runs against `tests/profile.py`, the smallest possible
subclass, so it exercises the base's own behaviour.
`tests/test_subclass_hooks.py` covers the extension points. Wording,
coverage boxes and extra tools that belong to one deployment are tested
in that deployment's repository.

Do not run `ruff format` across the repo; the source is hand-wrapped and
not format-clean.

## Releases

**1.15.6** -- `search_spatial_layers` gives the `not_published` note
also when it lists layers that share one word with the query ("police
beat" listed the police facilities layer and said nothing), as
`find_gis_content` already did.

**1.15.5** -- an unknown field name in a WHERE clause that nothing is
spelled like (`FullName` on a layer with `STREET_NAME`) is answered
with the layer's fields that share a word with it, or with every field
of a layer of 30 fields or fewer, so the caller can correct it without
a `get_layer_schema` call.

**1.15.4** -- the spanning tool refuses a field with too many values
before it reads the polygons. The refusal added in 1.15.1 came after
up to 5,000 polygons were fetched with their geometry (about 12
seconds on a parcel layer). Where the service can count distinct
values (`supportsCountDistinct`), one count request now decides it
(about 3 seconds). The source count and its bounding box are read
together, so a call that goes on is no slower.

**1.15.3** -- a service with no layer 0 says which layers it has. The
tools read layer 0 unless told otherwise, and ArcGIS answers "The
requested layer (layerId: 0) was not found" (or, to a query, just
"Invalid URL") for a service that starts at another id. The error now
lists the service's layers and says to pass `layer_index`. A layer the
service lists but refuses is reported as probably being republished.

**1.15.2** -- one tool call makes at most three retries in all
(`CALL_MAX_RETRIES`), across every request it sends. Each request was
retried up to twice on a 5xx or a connection error on its own count, so
a call that sends many requests sent a failing upstream three times as
many. A passing failure is retried as before.

**1.15.1** -- the spanning tool bounds what one call can send upstream
(from a security review):

- **More than 200 distinct classification values is refused**
  (`SPANNING_MAX_VALUES`) before any query is sent. The tool sends one
  spatial query per value, so a field with a value per polygon (an id)
  sent thousands from one call; a zoning layer has about 50.
- **At most 300 spatial queries per call** (`SPANNING_MAX_QUERIES`),
  counting the per-polygon fall-back and the second look. The rest are
  reported as skipped, with the reason.
- **A rate-limit answer stops the queries still waiting**; before, they
  were all sent anyway.

**1.15.0** -- two more speed changes from the same review:

- **Pages of a large fetch are requested four at a time**
  (`PAGE_CONCURRENCY`; 1 restores one at a time). The first page is
  still fetched alone, to learn the server's page size; the answers
  are read in order with the same end, stall and short-page checks. A
  page cut short midway drops the answers fetched past it and the rest
  is read one page at a time. 5,000 address points: 1.8-1.9 s to
  0.8-1.0 s uncached, 0.7 s to 0.2-0.4 s when the upstream had them
  cached. This is the fetch behind aggregate_by_polygon,
  coverage_by_polygon and the spanning tool.
- **A topic with a synonym runs each portal search once.** The search
  that decides whether "plats" finds anything is now the one the
  answer is built from.

**1.14.0** -- three speed changes from a review (timings measured
against Anchorage's portal, December 2026):

- **Idle upstream connections are kept for 60 s** (`KEEPALIVE_EXPIRY_S`;
  httpx's default is 5 s). A metadata GET took 59 ms on a kept
  connection and 256 ms on a new one.
- **No portal search at startup** (`CHECK_PORTAL_AT_STARTUP`, now
  false). `initialize()` went from 576 ms to 167 ms; a portal that is
  down shows as an error on the first tool call instead of at startup.
- **The field-name scan reads `<service>/layers` once per service**
  instead of the service root and then each layer. A find_gis_content
  topic that matches nothing: 46 upstream calls and 2.8 s before, 20
  calls and 1.6 s after. A server without `/layers` is read as before.

**1.13.0** -- topic searches put the matches that show the topic first.
The portal matches a topic against text a caller never sees (an item's
description, the names of its layers and fields) and against other
forms of the word: "schools" listed a camping-restrictions layer and a
2016 land use plan between the school layers. In find_gis_content and
search_spatial_layers, direct matches with a topic word in their title,
tags or summary now come first, and the rest follow with a
`matched_inside_item` caveat naming them. Nothing is dropped; the
related-term and title-word layers still come after both. No note when
every match shows the topic, or none does.

**1.12.0** -- two findings from five days of production logs:

- **get_layer_schema names the service's other layers.** Called with no
  `layer_index` on a service that holds several layers, it answers with
  layer 0's schema and an `other_layers` caveat listing the rest, as the
  data tools already did. A schools service (points, then attendance
  areas) and a streets service were both read with no such hint.
- **A deployment can list topics its portal does not publish.**
  `TOPICS_NOT_PUBLISHED` maps the words of a topic to a note. When
  find_gis_content or search_spatial_layers finds nothing for such a
  topic, or (find_gis_content) only items sharing one of its words, the
  answer carries a `not_published` caveat with that note. A search that
  matches every word never shows it, so a layer published later is
  found. Empty in the shared plugin.

**1.11.0** -- three findings from two days of production logs:

- **query_data says when IS NULL misses blank text.** Many hosted
  layers store an empty text value as '' rather than NULL, and IS NULL
  does not match ''. For each text field a WHERE tests with IS NULL,
  the records it would match with `= ''` in its place are counted, and
  a `blank_not_null` caveat gives the count and the clause to write
  instead (`(F IS NULL OR F = '')`).
- **search_spatial_layers lists the same extra layers as
  find_gis_content**: those under a related term (a deployment's
  `TOPIC_SYNONYMS`) and, when few layers match every word, those with
  one of the words in their title, each with a `related_term_layers` /
  `title_word_layers` caveat.
- **spatial_query_point's coverage note follows the point.** A result
  with features no longer carries `limited_coverage` (the layer covers
  that point, whatever share of the region it spans); an empty result
  for a point outside the layer's extent carries `outside_coverage`.

**1.10.0** -- a shorter `tools/list`:

- **Output schemas are sent in a short form.** Every client downloads
  every tool's schemas at the start of every session, and output
  schemas were 58% of that. `get_tools` now passes each one through
  `_advertised_output_schema`: `caveats` names only `code` and
  `message`, `query` (an echo of the arguments) is a plain object, and
  `"minimum": 0` is dropped. Each change only loosens the schema, so
  results are unchanged and still conform; the full schemas in
  `TOOL_OUTPUT_SCHEMAS` remain what the tests hold results to, and the
  tests now check every result against both forms.
- Six descriptions that are sent on three or four tools each are
  worded more briefly.
- Anchorage's listing went from 82.8 KB to 64.3 KB. Names,
  descriptions and input schemas are untouched. A test sets a size
  budget so the listing does not grow back unnoticed.

**1.9.0** -- a faster `coverage_by_polygon`, and one placement fix:

- **Overlay queries overlap.** `coverage_by_polygon` sent one query per
  batch of 50 targets, each after the last, so 800 targets were sixteen
  round trips in a row. Up to `COVERAGE_BATCH_CONCURRENCY` (4) now run
  at once; results are read in batch order, so the answer is the same.
  On Anchorage's parcels and buildings an 800-target call went from
  about 2.5 s to 1.0 s. A failed query cancels the rest.
- **A shape in several parts is placed by its largest part** when its
  centroid falls in none of them. Parts lying north and south of each
  other used to fall through to the first corner of the first part, a
  point on the boundary that could belong to the neighbouring polygon;
  parts side by side went to the widest, not the largest. This is the
  point `aggregate_by_polygon` and `coverage_by_polygon` assign by.

**1.8.0** -- accuracy, from a review of the analytics:

- **Datetimes at 00:00:00 UTC keep their time** when the column holds
  times of day. 3 PM in Alaska is midnight UTC, and printed as a bare
  date it read as the next day. A column whose values are all at
  midnight UTC is still shown as dates.
- **`Shape__Area` / `Shape__Length` outside `coverage_by_polygon`** (a
  `query_data` row, an `aggregate_by_polygon` sum) carry a
  `web_mercator_measure` caveat with the factor at the layer's
  latitude: the stored area is about 4.3 times true square metres at
  Anchorage and was returned without a word.
- **`coverage_by_polygon` at its target cap** leads with PARTIAL, says
  "measured targets", and sets `summary.truncated`. The headline used
  to read as a complete count. Uncorrected areas are labelled "as
  stored", not "Web-Mercator m2".
- **`aggregate_by_polygon` with `first_match` on overlapping polygons**
  (stacked attendance areas, overlay districts) says how many features
  lie in more than one group (`overlapping_polygons_first_match`); NULL
  sum values are counted (`sum_values_missing`).
- **`get_distinct_values` `like`** treats `%` and `_` as the characters:
  `like='R_2'` no longer matches `R-2` and `R12`.
- **Buffered matching** uses ellipsoidal metres per degree; a half-mile
  buffer was about 3 m short at 61 N.

**1.7.1** -- from a review of 1.7.0 the same day:

- The nearest-first rows of `spatial_query_point` were called both "not
  a sample" and "a SAMPLE, repeat with limit=N". A cut page of nearest
  rows now says only that it is the N nearest of M; when the server cut
  what was read, the note gives the number actually measured.
- Distance across the antimeridian takes the short way round.
- The title lookup for an item id covers data items as well as layers.

**1.7.0** -- six changes from the same week of logs:

- **`spatial_query_point` with a distance returns the nearest first**,
  each row with `distance_<units>` from the point (0 inside a polygon).
  It reads up to 200 features within the distance and measures each, and
  says when more than that are in range. Callers used to narrow the
  distance call after call to learn which feature was closest.
- **`spatial_query_polygon` takes a line or a point as `filter_geometry`**
  when a `distance` is given: LineString, MultiLineString, Point,
  MultiPoint. A client had drawn thin rectangles along street segments,
  eleven calls in a row.
- **`find_gis_content` on a topic of several words** also lists layers
  whose title has one of the words when at most one queryable layer
  matches them all ('street owners' found a crash layer and none of the
  street layers). A topic with a synonym lists the layers under the
  related term after its own hits, not only when it finds nothing, and
  `TOPIC_SYNONYMS` may be keyed by a whole topic ('right of way').
- **A layer's title passed as an item id** is used when exactly one item
  has that title (caveat `item_resolved_by_title`); otherwise the
  refusal lists the items with a title like it and their ids.
- **WHERE clauses up to 6,000 characters** (was 2,000). A GET to a
  layer's `/query` with a long query string is sent as a POST.
- **`_query_result_banner_brief`**: a deployment's layer banner can have
  a one-line form, used on a complete result of at most 5 records.

**1.6.1** -- two discovery fixes from a week of production logs:

- **`search_layers_by_field` without `service_keyword`** used the field
  keyword as the service filter, so a keyword no service title mentions
  ('ROW') inspected nothing and the answer blamed a `service_keyword`
  the caller never gave. It now inspects the services that mention the
  keyword and fills the pool with the most-viewed services, says which
  pool it read, and says a field elsewhere is not ruled out.
- **`find_gis_content` lists data layers before gallery viewers**, in
  the text and in `items`. `limit` is documented as per source.

**1.6.0** — one new tool and two additions, from the same review of
production use:

- **`count_by_field`** (15 shared tools now): the records of a layer
  per value of one field, or two for a cross-tab, in one request, with
  the total. A client counting streets by owner and maintainer had made
  14 calls, one count per value. Values stay as stored (what a WHERE
  clause must match) with a label beside a code or a date; NULLs are a
  group; `layer_index` and `where` apply. A deployment that asserts its
  tool count must add one.
- **`spatial_query_point` takes `distance` and `units`**: the features
  of a layer of any geometry type within that distance of the point
  ("which trails are within 500 feet of here"). Without a distance a
  line or point layer is still refused, now with that advice.
- **`TOPIC_SYNONYMS`**: when a `find_gis_content` topic finds nothing
  under its own name and has a known synonym, the synonym is searched
  and a `topic_synonym` caveat says so. Ships with landmark(s) ->
  historic; a deployment overrides the table to add its own.

**1.5.6** — the tools that work on two layers take a layer index for
each item: `source_layer_index` / `aggregation_layer_index`
(`aggregate_by_polygon`), `target_layer_index` / `overlay_layer_index`
(`coverage_by_polygon`), `source_layer_index` / `container_layer_index`
(`filter_by_polygon`), `source_layer_index` /
`classification_layer_index` (the spanning tool) and
`filter_layer_index` (`spatial_query_polygon`). Until now they read
layer 0 of each service, so a schools service whose layer 0 is the
school points could not have its attendance areas (layers 1-3)
aggregated into, filtered by or spanned at all. An item read at its
default layer of a multi-layer service carries an `other_layers` caveat
naming the argument, and "must point at a polygon layer" lists the
service's other layers. Two layers of one service are no longer refused
as a layer against itself.

**1.5.5** — one regression from 1.5.3 and the findings left over from
the review of 1.4.1, each reproduced first:

- **Regression.** 1.5.3 kept narrow pieces of an area at their full
  outline, which matched every neighbour sharing their edge: of
  Anchorage's 517 PLI parcels it reported 44 as split-zoned instead of
  29, and of the 15 added, 14 overlapped the second zone by under 1% of
  their area (measured on full-precision geometry). Narrow pieces are
  now kept shrunk by 2 m; the count is 29 again.
- `find_features_spanning_classifications` takes a second look at
  source features that touched no value and counts each in the area
  that contains it outright, so a lot narrower than 16 m is no longer
  without a zone.
- `filter_by_polygon` reports `complete: true` and a total for a result
  that was not cut.
- `coverage_by_polygon` treated any area field as the layer's projected
  geometry area: with an assessor's `Lot_Size` as the denominator a lot
  21.4% covered read as 8.6%. An attribute against the geometry area is
  refused; two attributes are compared as stored and labelled so.
- Count-only `aggregate_by_polygon` asked for a field named `OBJECTID`,
  which fails on a layer whose id field is `FID`.
- `find_gis_content` with a topic written "zoning: R-1" found nothing
  (the portal reads a colon as a field qualifier). It searches the
  subject and says the value is a filter for `query_data`.
- The WHERE validator refused valid ArcGIS SQL: `SUBSTRING(f FROM n
  FOR m)`, `TRIM(BOTH ' ' FROM f)`, `TRUNCATE(f, n)`, `LOG10`, `SIGN`,
  the trigonometric functions, `CURRENT_USER`, `DOUBLE PRECISION`,
  `N'...'` literals and dotted field names. A bare `FROM` or
  `TRUNCATE` is still refused.
- `get_distinct_values` on a date field printed epoch milliseconds and
  advised pasting them into `field='<value>'`. It shows the dates and a
  `DATE '...'` example; the structured values stay as stored.

**1.5.4** — a tool that does not declare `layer_index` refuses it,
naming the tools that take it. The polygon-analysis tools used to drop
the argument and read layer 0, while a hint said it worked on "the other
data tools"; the hint now names the five that do.

**1.5.3** — three findings from a review of 1.5.0:

- The 8 m boundary rule deleted any piece of an area narrower than
  16 m (a 50-ft lot zoned on its own, the neck of a flag-shaped zone),
  so nothing could match it. Such a piece now keeps its full outline.
- `filter_by_polygon` tested the shrunk area only, so a small feature
  wholly inside the area but near its edge was left out (a garage in
  the corner of a lot), and an empty result carried no caveat. It now
  returns what reaches into the shrunk area plus what the area as drawn
  contains outright, and always states the rule. On 40 Anchorage
  residential lots this returned 62 buildings where 1.5.0 returned 60
  and a plain intersect 74 (the rest being neighbours' buildings on the
  lot line).
- The `layer_reloading` caveat re-read stale layer metadata only after
  an empty result. A half-loaded layer answers with a low count as
  readily, so metadata cached for more than a minute is now re-read
  before any result.

**1.5.2** — `find_features_spanning_classifications` answered with a
tool error when no classification polygon lay near the source features
(1.5.1 introduced this). It is an answer again: zero rows and a
`no_classification_nearby` caveat. A `classification_where` that matches
nothing anywhere is still refused.

**1.5.1** — `find_features_spanning_classifications` read an arbitrary
1,000 polygons of the classification layer. Anchorage's zoning layer
has 1,703, so a parcel whose own zone was not among the 1,000 matched
no value, or only its neighbours': on one 746-parcel neighbourhood, 7
parcels came back with no zone at all. The tool now reads only the
classification polygons inside the bounding box of the source features
(30 polygons for that neighbourhood, and 2.4 s instead of 8.6 s), the
cap is 5,000, and "more polygons than the cap" is known exactly instead
of guessed from a nearly full fetch. A service that cannot return an
extent is read whole, as before.

**1.5.0** — from a review of two weeks of production use of Anchorage
GIS (2026-12-07):

- `layer_index` on `query_data`, `spatial_query_point`,
  `spatial_query_polygon` and `get_distinct_values`. They read layer 0
  of a service and nothing could point them elsewhere, so a schools
  service answered with its school points and its three attendance-area
  layers were unreachable. A call that defaults to layer 0 of a service
  holding several layers now carries an `other_layers` caveat naming
  them; an index the service lacks is refused with the list.
- `layer_reloading` caveat. A hosted layer answers queries while its
  publisher reloads it: an address layer reported 36,000 of 129,700
  rows and "no records" for streets that exist. A layer whose
  `schemaLastEditDate` is under 30 minutes old now says so on those
  four tools, and an empty result re-reads the layer's metadata rather
  than trust a cached copy from before the reload.
- `query_data`: when the count request fails and the page is full, the
  result is marked truncated (`limit_reached`). It read as the whole
  set.
- `query_data` on an item with no service URL (a Web Map) returns the
  not-queryable message; it raised an AttributeError.
- `filter_by_polygon` and `find_features_spanning_classifications`
  count a line or polygon as in an area only where it reaches more than
  8 m inside it (`EDGE_TOLERANCE_M`, `edge_tolerance` caveat). With a
  plain Intersects test, on areas simplified to about 5.5 m, a parcel
  sharing an edge with the next zone was in both: 62 of 349 parcels in
  a live sample. Point layers and `spatial_query_polygon` itself are
  unchanged.

**1.4.1** — `find_gis_content` lists an item once. A gallery group
that holds Feature Services (a Hub catalog) returned the same item from
the gallery search and the layer search, so one layer was counted as
two queryable layers. The layer-search copy is kept.

**1.4.0** — discovery answers that sent the model the wrong way, each
seen on Anchorage GIS:

- A Survey123 submission form (type keywords `Survey123` and
  `FieldworkerView`) is a Feature Service that allows no queries. It is
  now listed with `queryable: false`, and a query on one is refused
  with the reason before any request is sent. An upstream "This
  operation is not supported" error is explained the same way.
- `find_gis_content` retries a multi-word topic that matched nothing as
  an any-word search ("snow plow routes" found nothing; "plow" finds
  the layer). The result opens with a PARTIAL MATCH line and a
  `matched_any_word` caveat. A field-name match still wins.
- The field-name scan returns the layers it had read when its time
  limit ends, instead of nothing.
- The ambiguity warning (`multiple_queryable_layers`) counts only
  queryable layers whose title carries a word of the topic. It fired
  on nearly every search.
- `spatial_query_point` and `spatial_query_polygon` report
  `total_count` and `complete: true` when the page was not cut. They
  reported `total_count: null, complete: false` for a one-row answer.

**1.3.3** — the refusal for a service URL in another ArcGIS Online
tenant names the configured org id as written in the config, not
lowercased. Message text only; the match is unchanged.

**1.3.2** — `__version__` matches the tag again (1.3.1 shipped still saying 1.3.0). No code change.

**1.3.1** — `aggregate_by_polygon` says a capped source fetch first.
When the source read stops at the feature cap, every count and sum is
partial; the result already carried a `source_cap_reached` caveat, but
the text put it after the table, where a model reading the rows had
already taken them as totals. The text now opens with a
`**PARTIAL RESULT:**` line, and `summary` gains an optional boolean
`source_truncated`, so `tools/list` changes.

**1.3.0** — `find_gis_content` falls through to field names when no item
matches. The portal search reads titles, tags and descriptions, never
field names, so a topic that is an attribute rather than a layer ("speed
limit" is a field on Anchorage's streets layer) came back as "nothing
found" and was reported to users as missing data. When both item
searches are empty the tool now reads the field lists of the
`FIELD_FALLBACK_SERVICES` (20) most-viewed Feature/Map Services and
returns the layers where one field's name or alias contains every word
of the topic. Those items carry `source: "field_match"` and a
`matching_fields` list, and the result leads with a
`matched_by_field_name` caveat that says how many layers were checked.
It runs only on an otherwise empty answer, through the metadata cache,
under an 8 s limit; any failure gives the old "nothing found" answer. A
deployment sets `FIELD_FALLBACK_SERVICES = 0` to turn it off. The item
record's `source` enum gains `field_match`, so `tools/list` changes.

**1.2.4** — `WhereValidator.validate_against_schema` takes an optional
`schema_hint`: the sentence that ends an unknown-field error. It
defaults to "Call get_layer_schema to see all available field names.",
so nothing changes for an `ArcGISHubPlugin` deployment. A server that
uses the validators without the plugin (anchorage-parcels-mcp) has no
`get_layer_schema` tool and was replacing that sentence in the message
after the fact; it now passes its own.

**1.2.3** — `coverage_by_polygon` counted an overlay feature once per
batch of targets it touched. Targets are queried in batches of 50, and a
building that intersects targets in two batches comes back from both
queries. The code de-duplicated on the GeoJSON feature `id`, but ArcGIS
only sends an `id` when the object-id field is among `outFields`, and
only the area field was requested, so every `id` was `None` and nothing
was ever de-duplicated. On the deployed Anchorage server one parcel read
38% covered in a 400-target call and 19% queried alone; 47 of 400
targets changed once the duplicates were removed.

- The overlay query now requests the layer's object-id field, and
  features are de-duplicated on the id, else the object-id attribute,
  else (for a layer with neither) the feature's representative point and
  area.
- The paged fetch's guard against a server that ignores `resultOffset`
  keyed on the same missing `id` and so never fired for such fetches; it
  now falls back to comparing the page's first feature.

Coverage figures for calls with more than 50 targets can go DOWN with
this release; the earlier figures were overstated.

**1.2.2** — the aggregation-layer cache, now that it outlives a request.
Until opencontext-core 1.5.0 a plugin object lived for one Lambda request,
so `aggregate_by_polygon`'s cache of boundary polygons was never reused;
since 1.5.0 one object serves a warm container for hours and the cache is
real. Two things about it were only safe while it was not:

- **Freshness.** A cached set was served for 24 hours with no check, so a
  layer edited upstream was bucketed against the old boundaries under a
  fresh "Retrieved" stamp. A set is now reused only while the layer's
  edit date (from its metadata, itself cached for an hour) is unchanged;
  a layer that reports no edit date is cached for one hour, not 24.
- **Memory.** The cache was bounded at 32 entries, not by size: one set
  of ~5,000 simple parcel polygons measured ~9 MB in memory, so a full
  cache was ~290 MB, and any caller could fill it by varying `agg_where`.
  It is now also bounded at 16 MB of polygon JSON in total (on the order
  of 130 MB in memory), evicting least-recently-used sets; a single set
  larger than that is returned without being cached.

No change to a result computed from current data.

**1.2.1** — clearer errors, found by probing every tool on a live server
with bad input. No change to a successful result:

- `get_layer_schema` with a `layer_index` the service does not have says
  so and lists the indexes that exist. It answered "Tool execution
  failed (RuntimeError)": ArcGIS sends that error with an empty message.
- An inline `filter_geometry` must be WGS84 longitude/latitude. A
  polygon in projected coordinates (or latitude first) matched nothing
  and was reported as "no features"; it is now refused, as is a ring
  with fewer than four positions.
- An item of another ArcGIS account with no `orgId` is no longer said to
  belong to "org None".
- `date_format` and `layer_type` reject values outside their enum
  instead of silently using the default.
- `filter_by_polygon`: the text for a container filter that matches
  nothing no longer begins "Error:" on a result that is not an error.

**1.2.0** — four more findings from the same review. The first changes
numbers callers see, which is why this is a minor release:

- `coverage_by_polygon` credits an overlay feature to every target
  whose polygon contains it. It stopped at the first, so of records
  stacked on the same ground (the units of a condominium, a lease
  record over its parcel) all but one read 0% covered. Targets that
  tile are unaffected. A `stacked_targets` caveat says when it applies.
- `coverage_by_polygon` sizes its overlay queries by geometry. Fifty
  detailed targets could exceed the filter caps and fail the call with
  an error about a `filter_geometry` the caller never passed. A single
  target over the cap is queried by its bounding box.
- `find_features_spanning_classifications` joins rows on the layer's
  own object-id field, whatever it is called, fetches that field even
  when `out_fields` is narrowed (it used to re-fetch every row one
  request at a time), and treats object id 0 as a row.
- Longitude differences are taken the short way round at the
  antimeridian: a buffer reaches across +/-180, and the centroid of a
  geometry with parts on both sides stays between them.

**1.1.1** — the per-call time budget is a real deadline.

- Each upstream request is cut off when the call's budget runs out. The
  budget was applied as an httpx timeout, which bounds each read rather
  than the whole request, so a response that kept trickling in could
  run past the budget and the function's own timeout.
- The feature-matching loops of `aggregate_by_polygon` and
  `coverage_by_polygon` check the budget as they go. They never wait on
  the network, so nothing stopped a long one; it now ends with an error
  that says to narrow the request.

**1.1.0** — results that were wrong or partial without saying so, from
a review of 1.0.0. Three changes are visible to callers and are why this
is a minor release:

- `aggregate_by_polygon` with `buffer_distance` now defaults to
  `overlap_policy=all_matches`: a feature within range of several
  polygons is counted for each (rows overlap, and a caveat says so).
  `first_match` gave it to whichever polygon the server listed first.
- An aggregation layer with 5,000 or more matching polygons is refused
  instead of being cut to the first 5,000.
- A `limit` (or other count) of zero or below is an error, not a false
  "nothing found".

Also fixed:

- `spatial_query_point`, `spatial_query_polygon` and `filter_by_polygon`
  report the real total and `truncated: true` when cut at `limit`.
- Paged fetches follow `exceededTransferLimit`, so a layer whose
  `maxRecordCount` is under the page size is read to the end.
- The centroid of a small polygon is computed about a local origin; on
  raw lon/lat a 10 m square's centroid landed a block away.
- Service URLs with `.`/`..` segments, a query string, or a
  non-service path on the portal host are refused (the first walked out
  of the organisation allowlist).
- NaN and infinity are refused for numeric arguments; an explicit null
  means "not supplied"; a wrong-typed string argument is named.
- A layer banner (`_query_result_banner`) reaches the structured result
  as a `layer_notes` caveat, for every record-returning tool.
- A caller's search text is parenthesised, so an `OR` in it cannot
  escape the group / organisation / item-type scope.
- `coverage_by_polygon` computes the percentage from true areas when
  the two layers are in different projections.
- `get_distinct_values`, the spanning tool's cap notice and failed
  count, `search_layers_by_field`'s unread services, inline
  MultiPolygon filters, sums over duplicate fields or a field named
  `count`, and source features without geometry: each now says what
  happened.
- The WHERE validator no longer refuses field names that merely contain
  `sp_` / `xp_` (`INSP_DATE`, `EXP_DATE`), and accepts
  `EXTRACT(YEAR FROM field)`.

**1.0.0** — extracted from the Anchorage GIS deployment
(`anchorage-gis-mcp` at `7897032`), generalised with the Alaska
Geoportal's additions: several gallery groups, partner organisations and
their on-prem hosts, result labelling by publishing agency, equal-area
projections, and CAST type names in the WHERE validator.

## Origin

Built on [OpenContext](https://github.com/CityOfBoston/OpenContext) (City
of Boston Department of Innovation and Technology, MIT).
