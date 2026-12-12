# Incident coverage contract

`GET /api/v1/incidents` returns bounded physical incidents, preliminary
observations, and per-hazard coverage without model inference. The executable
provider matrix lives in [Disaster source capabilities](disaster-capabilities.md).

## Evidence and identity

| Record | Incident treatment |
| --- | --- |
| Admitted physical event | One row per resolved physical identity |
| Preliminary observation or raster acquisition | Separate observation, outside the physical count |
| Warning, forecast, or mapped footprint | Separate source product |
| Impact or response report | Situation evidence with its own scope and publication time |
| Publication or correction about an older incident | Update to the evidence view, with original onset intact |

Worldwide discovery unions configured sources before hazard-specific identity
resolution. Provider tier chooses the preferred representation within one
resolved event. Preserve corroborating URLs, event and lineage IDs, source and
retrieval times, geometry meaning, and measurement provenance. A shared source
family alone cannot establish identity or independent corroboration.

Country association requires admitted evidence. An offshore event may remain
countryless. Records without usable source geometry remain available in the
list. Source availability and occurrence are independent.

## Coverage states

| API state | Meaning |
| --- | --- |
| `events_found` | The bounded scan returned admitted incident records |
| `no_matching_records` | The completed attempt returned no usable match |
| `degraded` | The response discloses incomplete acquisition or admission |
| `unavailable` | The requested capability could not execute or supply usable coverage |

An empty scan or a missing prior event supplies no evidence of resolution.
The ongoing view requires a source-backed lifecycle state. GDACS date ranges
describe occurrence intervals. EONET's valid explicit closure timestamp can
support an ended state.

## Query and freshness

- `view` selects `recent`, `ongoing`, `recently_updated`, or `historical`.
  Recent uses occurrence. Recently updated uses source publication or update time.
- Filter with `hazard`, alpha-3 `country`, and `search`. The rolling window
  accepts 1–30 days and defaults to seven. The historical view also accepts
  timezone-aware `occurrence_start` and `occurrence_end` on intervals up to
  366 days.
- `acquisition_limit_per_disaster` caps acquisition at 500 records by default.
  The legacy `limit_per_disaster` parameter remains accepted.
- `page_size` accepts 1–100 results. An opaque cursor belongs to one query
  snapshot. An expired cursor returns HTTP 410 and requires a fresh read.
- `scan_complete`, `records_seen`, and `truncated` describe acquisition.
  `has_more` describes pagination of the retained results.
- PostgreSQL reads use the worker's materialized projection. The standalone API
  performs bounded on-demand acquisition and can mark a retained response stale.

Provider coverage is bounded and varies by hazard, source, region, and time.
See the [provider reference corpus](../evaluation/provider_reference_corpus.v1.json)
and [promotion status](capability-status.md) for the available evaluation evidence.
