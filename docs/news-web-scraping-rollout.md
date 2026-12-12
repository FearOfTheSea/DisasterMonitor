# Approved publisher feeds

This page covers the scheduled metadata lane. It runs alongside GDELT and
feeds the provisional news observation pipeline. For incident promotion and
latency metrics see [News sensing](news-sensing.md).

## Admission and runtime

Each publisher record names the source, approved HTTPS hosts and paths,
robots and terms review, expiry, contact-bearing user agent, crawl interval,
request limit, and response cap. Review access and retention before enabling
a source. Disabled, expired, and out-of-scope sources are excluded.

The fetcher checks destinations and redirects against source policy, rejects
non-public addresses, limits content types and response sizes, and uses
conditional GETs. Bounded deterministic parsers accept RSS/Atom or supported
sitemap metadata. Feed entries preserve publisher, headline, canonical URL,
available source timestamps, and stable identifiers. The worker keeps fetch
state and audits in PostgreSQL. Repeated failures open a per-source circuit.

The packaged registry admits NASA Earth Observatory Natural Events. The entry
permits one request per 15 minutes, caps responses at 1 MB, and expires on
15 March 2027. Preserve attribution and exclude NASA logos and third-party
material. Set
`APPROVED_WEB_SOURCE_REGISTRY_PATH` to a reviewed source registry to override
it. An empty registry disables the lane. Restart workers after registry
changes. [Packaged registry](../apps/api/src/disaster_monitor/infrastructure/news/resources/approved_publishers.v1.json)

Metadata-only retention applies to this lane. Operator-started Discovery scans
have their own bounded publisher acquisition journal and retain accessible
source captures separately from interpretation. Inspect a capture through its
scan or incident context. [Provider rights and retention](provider-rights.md)

## Promotion

Broader publisher rollout requires source-specific approval, automated review
and budget controls, parser drift and latency metrics, and an observation-only
pilot. The transport checks DNS before requests. Live promotion also requires
an egress allowlist or transport-level DNS pinning.

Compare pilot and shadow results against an independent timestamped denominator.
Report recall within 12 hours and publication-to-visibility latency by source,
hazard, language, and region. Exclude unresolved publication timestamps from
latency calculations. [Capability and promotion status](capability-status.md)
