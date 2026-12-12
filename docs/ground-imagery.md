# Event-focused Ground view

Ground view shows Sentinel-1 radar and Sentinel-2 optical observations for a
selected incident. It provides regional visual context. Use the capture time,
acquisition footprint, and measured coverage to interpret each image.

## Desktop workflow

1. Open an incident, then select **Find imagery** from Event Overview.
2. Review the incident core and inspection boundary. For incidents with no
   defensible impact region, choose a center and a 5, 15, or 30 km circle.
   GDACS flood list points are locators and require this operator input.
3. Review the public CDSE STAC results for each sensor. They identify baseline,
   first useful, and latest useful selections. **Find imagery** can prepare
   available overview selections automatically when rendering is ready.
4. Inspect a prepared observation for preview, tile coverage, and provenance.
   Prepare another selection when available. The panel offers side-by-side
   and swipe views when before and after artifacts share a grid.
5. Refresh to look for new acquisitions. Reopen the saved request to inspect
   completed work and its retained capture metadata.

Preparation uses server-side `CDSE_CLIENT_ID` and `CDSE_CLIENT_SECRET`.
`GET /api/v1/ground-imagery/readiness` reports `credentials_required` when
only catalog browsing is available. Ground catalog search results can be
incomplete or include products that the Process API cannot yet render.

## Region, quality, and provenance

The region resolver retains the source and geometry role for each core. It
builds a metric inspection grid with a default 2 km context margin and a
2,048-pixel limit per side. A user-selected circle is labelled independently
of any measured hazard extent.

Preparation verifies the selected product and grid before publishing a
checksummed COG. Sentinel-2 uses scene classification and data validity to
measure usable, obscured, uncertain, and uncovered fractions. Sentinel-1
reports valid radar coverage. An optical artifact can be delivered with zero
usable pixels. Transparent tiles represent missing source pixels.

An acquisition footprint is the area imaged by the sensor. Neither footprint,
radar brightness, nor optical visibility establishes damage, road passability,
building safety, or the absence of impact. Request and selection manifests
retain the region, sensing interval, recipe, quality, and artifact identity.

## API and operations

Under `/api/v1/ground-imagery`, request resources handle creation, inspection,
observations, region replacement, selection, preparation, refresh, cancellation,
and watch preferences. Request and selection manifests expose provenance.
Artifact routes serve a stored COG, tiles, or a bounded PNG preview. For exact
schemas, see the [route module](../apps/api/src/disaster_monitor/presentation/http/ground_imagery_routes.py).

The local API allows six catalog searches per rolling hour, 24 per day, and one
per incident per hour. Preparation allows four per hour and 12 per day.
Existing artifacts, queued work, and reopening a request consume no additional
slot. Reopened searches can refresh after an hour. HTTP 429 includes
`Retry-After`. These counters are process-local and reset on restart.

Standalone deployments save bounded request metadata beside artifacts and
mark interrupted preparations. PostgreSQL deployments use versioned requests,
leased jobs, bounded retries, and a reference-aware retention process.
Scheduled watches require operational workers. A standalone API returns 503 on
watch enablement. [Operational runbook](operations/runbook.md)

## Acceptance

A September 2026 Aichi flood smoke exercise produced both sensor artifacts.
The optical core was fully obscured and the radar core had valid coverage.
The Lam Dong exercise checked catalog acquisition for both sensors. The
target-host gate requires the independent evidence and resource checks recorded
in the [Ground acceptance manifest](../evaluation/ground_acceptance.v1.json).

```sh
uv run --directory apps/api python scripts/check_ground_acceptance.py --require-live
```
