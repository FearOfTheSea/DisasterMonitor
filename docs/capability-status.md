# Capability and promotion status

Implementation, automated verification, and promotion each require different
evidence. Automated fixtures establish bounded behavior. External and human
gates require locked provenance, rights, checksums, and the applicable evaluator.

## Family gates

| Family | Bounded implementation | Promotion evidence |
| --- | --- | --- |
| Source intelligence | Registry, catalog, bounded acquisition, and human source review | SI-A/B/C passed for the bounded runtime |
| Evidence world state | Physical identity, temporal claims, conflicts, and hypotheses | EW-A/B/C automated. External episodes and adjudicated outcomes pending |
| Multimodal | Operator image admission, analysis, and analytical map layers | Automated safety and browser checks. Held-out benchmark and operator study pending |
| Triage | Typed routing, prioritization, and bounded actions | TR-A/B/C automated. Blinded expert labels and episode evaluation pending |
| Decision support | Typed options, constraints, and lineage | DS-A/B/C automated. Blind review and held outcomes pending |
| Coordination | Least-privilege handoffs and deterministic merge | CO-A/B/C passed for bounded analytical coordination |
| Learning | Reversible analytical ranking with rollback | CL-A/B/C automated. Real trajectories and reviewer corrections pending |
| Operations | Snapshots, leases, freshness, projections, backups, and in-app watches | Automated replay and recovery. Deployment-specific supervised pilot pending |
| Humanitarian and field intake | Humanitarian context, unverified reports, review, and bounded handoffs | Automated trust-boundary checks. Field validity and operational suitability pending |
| P4 foundations | Open-signal primitives, imagery micro-review, isolated planning, and notebooks | Automated foundations. Live sources, external datasets, and operator utility pending |

Run the deterministic evaluators with
`uv run --directory apps/api pytest -q tests/evaluation`. Synthetic cases, model
judges, simulated participants, and repository-authored labels cannot satisfy an
external or human gate. [Multimodal evaluation](multimodal-awareness.md) ·
[Field trust benchmark](../evaluation/field_report_trust_benchmark.v1.json) ·
[P4 gates](p4-capability-gates.v1.json)

## Deployment-specific evidence

- **Discovery latency.** The 12-hour target requires an independently timestamped
  live-news denominator across hazards, regions, languages, corrections, and
  outages. The scheduler and timestamped projection provide the measurement
  mechanism. [News sensing](news-sensing.md)
- **Ground imagery.** The checked-in acceptance manifest records the required
  cases and target-host resource gate. In the October 2026 desktop exercise,
  six events yielded three artifacts. No useful post-event observation or
  comparison was available. [Ground view](ground-imagery.md) ·
  [Acceptance manifest](../evaluation/ground_acceptance.v1.json)
- **Contextual photographs.** The October 2026 repeat desktop sample returned
  zero accepted images across ten queries. [Event media](event-media.md)
- **Operational continuity.** Standalone desktop browsing and preparation run on
  demand. Scheduled watches need the database, scheduler, and worker.
  [Operational runbook](operations/runbook.md)

The product provides advisory evidence and local, in-app monitoring. It has no
public warning delivery, evacuation or resource-order authority, or external
watch notification channel. The repository has no supported multi-user cloud
deployment or production authentication/TLS setup.
