# Current-disaster reporting

A current report starts with one validated hazard and one explicit geographic
scope. Named-country and worldwide requests use the same trusted-source registry.
The runtime limits and two-hazard extension live in [Agent runtime](agent-runtime.md).

## Report flow

1. Normalize scope, information need, modality, time, and supported event hints.
2. Select configured providers by hazard, scope, and role. An unsupported
   combination returns `current_disaster_coverage_unavailable`.
3. Retrieve bounded event candidates. Select a physical event only when the
   hazard, geography, and evidence support it.
4. Retrieve associated situation evidence. Keep provider failures and missing
   coverage visible.
5. Reconcile observations and render attributable facts, conflicts, gaps, and
   retrieval time.

Dated named-place queries allow a bounded 14-hour acquisition tolerance. The
report retains the requested date and still requires a matching place. Worldwide
selection uses the hazard's ranking policy, with strongest-first available for
earthquakes when requested.

## Evidence rules

The registry rejects overlapping configured primary authority for a role, hazard,
and scope. Sources in both tiers can contribute. Primary metadata wins within a
resolved event when present. Secondary-only events, conflicting measurements,
and source limitations retain their own provenance.

A correction can supersede the current fact while preserving earlier revisions.
Counts retain source region and observation period. Missing observations remain
unknown. Magnitude, intensity, and modeled exposure cannot establish casualties
or damage.

GDACS requests include all three alert levels. The named-country path sends the
maintained country name, validates returned associations, and uses a bounded
global fallback when warranted. Event-linked Sendai rows are separate preliminary
situation evidence. [GDACS discovery](sources/gdacs-secondary-events.md) ·
[GDACS observed impacts](sources/gdacs-situation-reports.md)

See the [provider matrix](disaster-capabilities.md) for exact roles and
[incident coverage](coverage-design.md) for monitoring semantics. Official warning
artifacts, contextual photos, and Ground imagery retain their own authority.
[Warnings](sources/noaa-nws-weather-alerts.md) · [Event media](event-media.md) ·
[Ground view](ground-imagery.md)

## Configuration and checks

Set provider credentials and time limits in `apps/api/.env` or the process
environment. `GDACS_PROVIDER_TIMEOUT_SECONDS` controls GDACS independently of
`DISASTER_PROVIDER_TIMEOUT_SECONDS`. Optional providers and their credentials
are listed in the provider matrix.

Run `uv run --project apps/api python scripts/live_disaster_smoke.py` for a live
provider smoke check. The repository's automated checks use deterministic fixtures.
