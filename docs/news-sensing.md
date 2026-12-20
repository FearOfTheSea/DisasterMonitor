# Major-news disaster sensing

News sensing stores immutable observations from configured feeds. Active Incidents
shows qualifying reports as provisional candidates while they await corroboration.

## Runtime

The scheduler enqueues configured news feeds every 15 minutes. GDELT discovery is
enabled by default. Set `NEWS_SENSING_ENABLED=false` to disable the lane or
`GDELT_NEWS_ENABLED=false` to disable GDELT discovery. There are no licensed news
gateway endpoints or credentials in this design.

GDELT supplies broad index coverage. The rights-reviewed NASA Earth Observatory
feed is the packaged direct source. Compare direct-feed and GDELT
publication-to-observation delay once each has at least 30 samples. Keep the
existing defaults while samples are insufficient. [Approved publisher feeds](news-web-scraping-rollout.md)

The worker can retain reports from unfamiliar publishers. A candidate needs one
recognized hazard and major-impact wording. Warnings, exercises, and denied
impacts alone do not qualify. A separate observed impact can still qualify.
For example, a flood that displaced 200 families can qualify even when the
headline reports no deaths.

A report without a publisher date needs a usable index time and evidence of an
occurrence or impact in the headline. The index time can establish recency.
It supplies neither a publication date nor a physical occurrence time.

## Persistence and status

Migration `0009_news_candidates.sql` defines the two append-only tables.
The worker appends observations to `news_observation` and candidate revisions
to `incident_candidate_revision`. The projection tracks these clocks.

- `news_break_at` is visible only when supported by a publisher timestamp.
- `first_observed_at` records the first detection, including after timestamp corrections.
- `candidate_created_at` orders revisions in storage. The projected timeline keeps
  the original creation time across refreshes of the same candidate.
- `verified_at`, `monitor_visible_at`, and `assistant_ready_at` track separate milestones.

News-only candidates use `provisional_news_detected`. Automatic corroboration
requires a publisher date and one compatible provider incident within 72 hours.
The hazard and reported place must match. Competing matches stay separate.
The projection marks the matched incident `source_backed` and excludes rejected
candidates. News can supply provisional rows during provider outages, but
coverage remains degraded.

The browser labels provisional incidents and states that authoritative confirmation
is pending. Worldwide assistant answers read this same projection and use equivalent
language. A news report with no source coordinates can appear in the incident list but
cannot produce a map marker; the system does not fabricate a point.

## Claim boundary

The implementation creates the mechanism needed to measure a 12-hour objective. It
does not prove 12-hour global recall. Promotion still requires an independently
timestamped live-news denominator, approved public-web source coverage, and a
sustained evaluation across hazards, regions, languages, outages, duplicates, and
corrections.
