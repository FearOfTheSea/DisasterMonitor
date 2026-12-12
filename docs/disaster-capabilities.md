# Disaster source capabilities

The versioned source catalog records stable IDs, allowed hosts, rights, and source
playbooks. The executable registry selects providers by hazard, role, scope, and
configuration. Startup checks the catalog against those registrations.

Discovery identifies physical events. Situation providers and selected-event
products add evidence with their own authority. For response behavior see
[Current-disaster reporting](current-disaster-reporting.md).

## Current live capability matrix

| Provider | Tier | Role | Disasters | Scope | Additional requirement |
| -------- | ---- | ---- | --------- | ----- | ---------------------- |
| CEMS Global Flood Monitoring (GFM) | Primary | Flood observation and event-discovery registration | Flood | Named countries and worldwide | Class-1 observed flood statistics. Worldwide acquisitions remain observations |
| GDACS floods | Secondary | Event discovery | Flood | Named countries and worldwide | GloFAS/FloodList-derived curated events; centroid only |
| EMSC SeismicPortal | Secondary | Event discovery and scientific corroboration | Earthquake | Named countries and worldwide | Maintained-country validation; CC BY 4.0 FDSN event data |
| GDACS earthquakes | Secondary | Event discovery | Earthquake | Named countries and worldwide | NEIC-derived event observation; no modelled impact promotion |
| USGS | Secondary | Event discovery | Earthquake | Named countries and worldwide | Country validation for named scope |
| NASA EONET Wildfires | Primary | Event discovery | Wildfire | Named countries and worldwide | EONET geometry and maintained-country validation |
| GDACS wildfires | Secondary | Event discovery | Wildfire | Named countries and worldwide | GWIS-derived event curation; FIRMS-dependent upstream |
| NASA FIRMS observations | Secondary | Satellite observation | Wildfire | Selected named-country or worldwide event | `NASA_FIRMS_MAP_KEY`; exact event point; aggregated possible correlation only |
| NASA COOLR Landslides | Primary | Event discovery | Landslide | Named countries and worldwide | COOLR point and maintained-country validation |
| Copernicus EMS Rapid Mapping | Secondary | Mapping evidence | All six configured disasters | Selected named-country or worldwide event | Exact hazard category; shared GDACS ID or bounded time/centroid match; tropical cyclones require shared ID; delivered feasible DEL/GRA product |
| GDACS tropical cyclones | Secondary | Event discovery | Tropical cyclone | Named countries and worldwide | None |
| NOAA IBTrACS track reconciliation | Secondary | Scientific verification and map layers | Tropical cyclone | Selected GDACS named-country or worldwide event | Unique name/start/track match against v04r01 active subset |
| NOAA NHC/CPHC cyclone forecasts | Primary | Operational forecast map layers | Tropical cyclone | Selected GDACS named-country or worldwide event | Active Atlantic/Eastern/Central Pacific product; unique name/center match |
| Smithsonian / USGS Weekly Volcanic Activity Report | Primary | Event discovery | Volcanic eruption | Named countries and worldwide | Explicit WVAR eruptive-activity classification; day-precise starts become incidents and week-precise reports remain preliminary observations |
| GDACS volcanic eruptions | Secondary | Event discovery | Volcanic eruption | Named countries and worldwide | VAA/Smithsonian-derived event records; volcano point only |
| GDACS observed impact reports | Secondary | Situation evidence | Earthquake, flood, wildfire, tropical cyclone, volcanic eruption | Selected named-country event | Exact GDACS identity and validated Sendai rows |
| ReliefWeb | Secondary | Situation evidence | Earthquake, flood, wildfire, landslide, tropical cyclone, volcanic eruption | Named countries | `RELIEFWEB_APP_NAME` |

`Primary` and `Secondary` are routing tiers. Curated NASA catalogs, for example,
remain bounded observations with source-specific evidence authority.

## Source limits

- USGS, EMSC, and GDACS earthquake feeds can share originating catalogs. Their
  agreement alone does not establish independent confirmation.
- GDACS flood, wildfire, and volcano records retain GloFAS/FloodList, GWIS/FIRMS,
  or VAA/Smithsonian lineage. Hazard-specific rules govern exact source-pair
  reconciliation.
- IBTrACS is provisional track context for an already selected GDACS cyclone.
  NHC/CPHC supplies eligible forecast positions and cone geometry, with validity
  times. Its cone represents track-center uncertainty.
- WVAR reports with a week-precise start remain preliminary observations.
  Day-precise reports require an admitted eruptive-activity classification.
- FIRMS uses bounded VIIRS observations near a selected wildfire point. Its
  published hotspot products do not establish a perimeter or incident count.
- NASA LHASA remains an evaluation-only estimated-likelihood source.
  [LHASA evaluation](sources/nasa-lhasa-evaluation.md)

Source-specific admission, retention, and fixtures are in the
[source playbooks](sources/). See [Incident coverage](coverage-design.md) for
query and coverage states and [Capability status](capability-status.md) for
release evidence.

## Monitoring and association

Incident Watches track one disaster in one canonical country or worldwide.
The scheduler and worker apply the same admission and identity rules as Active
Incidents. Changes include new physical events, measurement or geometry changes,
source-set changes, observation gaps, and coverage transitions. Identical
observations produce no duplicate item. Failed or stale reads keep the last
successful comparison baseline. The UI exposes an in-app timeline and read state.
[Operational runbook](operations/runbook.md)

Compound-hazard correlation uses distinct records with admitted source points.
Earthquake-to-landslide pairs require at most 150 km and a landslide within
72 hours after the earthquake. Cyclone/flood pairs require at most 300 km and
72 hours in either direction. Pair IDs are stable and reversed pairs deduplicate.
These associations express proximity in time and space. They leave identity
and coverage intact.

## Extend the registry

1. Implement the appropriate application port in a provider-specific adapter.
2. Register the roles, hazards, scopes, configuration, and event eligibility.
3. Update catalog metadata, traceable rights, and the source playbook.
4. Test selection, failure, and exclusion using fixed provider payloads.

Add hazard behavior through the hazard policy and report profile. Preserve
normalized observations and deterministic assignment rationale. The country
catalog owns names, aliases, approximate query geography, and default timezones.
[Country catalog updates](country-catalog-automation.md)
