# Architecture

Disaster Monitor runs a Next.js desktop workspace and a FastAPI backend. The
backend owns provider access, model calls, and evidence policy. The browser uses
typed HTTP clients and renders source-backed state.

## Backend boundaries

```text
presentation → application → domain
infrastructure adapters → application ports and boundary models → domain
```

| Layer | Responsibility |
| --- | --- |
| `domain/` | Hazards, physical events, evidence, and deterministic domain rules |
| `application/` | Use cases, query bounds, evidence admission, and consumer-owned ports |
| `infrastructure/` | Providers, storage, adapters, and runtime assembly |
| `presentation/http/` | Request parsing, status codes, response schemas, and serialization |

`main.create_app` accepts typed `AppDependencyOverrides` or a prebuilt
`AppDependencies` container. `app_composition` assembles the API. The worker
uses the same investigation resource builder. `InvestigationResources` binds
the tool dependencies, deterministic report workflow, and provider lifecycle.
The HTTP-only `create_schema_app` registers the production routes without
constructing runtime adapters.

Adapters import application ports and boundary models. Composition roots may
import use cases to wire them. [Backend architecture tests](../apps/api/tests/unit/test_architecture_dependencies.py)
define the exact allowlist and also check relative imports.

## Application ownership

| Package | Responsibility |
| --- | --- |
| `incidents`, `evidence` | Discovery and watch observations, physical identity, evidence reconciliation, and snapshot history |
| `investigation`, `agent` | Request routing, bounded tool execution, evidence-based answers, and specialist coordination |
| `conversations` | Transcripts, query bounds, conversation context, and historical recall through ports |
| `ingestion` | Queued refreshes, watch scheduling, provider freshness, and projection writes |
| `sources`, `media_analysis`, `ground_imagery` | Source selection, contextual media, and event-scoped raster preparation |
| `decision`, `learning`, `planning` | Advisory artifacts, governed offline evaluation, and isolated scenarios |
| `field_reports`, `humanitarian`, `exposure` | Separate field intake and reviewed or attributable contextual evidence |

Active Incidents and watch refresh share admitted retrieval. Interactive
filtering and watch change detection remain with their respective consumers.
Ground imagery resolves region and time through an incident-context port.
Infrastructure implements CDSE, geometry, and artifact storage. Official weather
alerts use a separate port and retain their warning-product identity.

Consumers request narrow persistence ports for jobs, snapshots, evidence, or
operator actions. `OperationalRepository` aggregates those ports in composition.
PostgreSQL implementations share a DSN and preserve atomic watch refresh and
conversation deletion. Application queries own read bounds and missing-record
outcomes.

## Frontend boundaries

`apps/web/src/app` composes the map and desktop workspaces. Features own their
UI, state, clients, and styles. Shared code stays independent of app and
features. Features import another feature through its narrow `public.ts`
contract. ESLint and [frontend architecture tests](../apps/web/tests/architecture.test.ts)
enforce these rules and reject type-only cycles.

Workspace hooks own URL synchronization, selection, actions, and display
derivation. Explore stays mounted while a secondary workspace is open, which
preserves the OpenLayers instance and filters. OpenLayers adapters own map
rendering. Geographic assets and their provenance live under
`apps/web/public/atlas`.

The generated OpenAPI contract supplies TypeScript types and structural
validation. Handwritten checks cover semantic, geometry, and cross-record rules.

## Checks

Run `sh scripts/check_backend.sh` and `sh scripts/check_frontend.sh` from the
repository root. For the desktop browser suite, set `OPERATIONAL_DATABASE_URL`
to a test PostgreSQL database and `SCHEDULED_MONITORING_ENABLED=true`. Run
`SYSTEM_TEST_DESKTOP_ONLY=1 npm run test:system` from `apps/web`.

After an HTTP schema change, regenerate the contract with
`npm run generate:api-contract` from `apps/web`. Keep hand-maintained source
files under 1,000 lines and place each rule at the layer that owns it.
