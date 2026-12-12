# Agent runtime

The model interprets requests and can propose plans. Deterministic validation,
allowlisted tools, and normalized provider evidence establish current facts.
`RunDisasterAgent` owns assistant execution. General knowledge can use the
general model. Current evidence requests use the bounded investigation pathway.

## Request flow

Validate the interpreted task against exact fields, known countries, and
supported hazards. Use deterministic routing when interpretation fails and
the user intent is clear. Eligible plans run the following default sequence,
which also works without a model.

```text
list_sources_for_task
find_disaster_event
retrieve_situation_evidence
reconcile_disaster_evidence
compose_disaster_answer
```

Tool prerequisites control which artifacts enter the request workspace. A
deterministic sufficiency gate may allow one policy-selected follow-up before
the answer is composed. [Current-disaster reporting](current-disaster-reporting.md)

## Investigation Agent v1

Investigation Agent v1 is a bounded extension for exactly two explicitly named,
distinct supported hazards in one maintained country. It admits only current or
event-specific country-scoped evidence requests and builds the two target identities,
countries, and `DisasterQuery` values deterministically. The interpretation model may
still propose response language and bounded Operator Agent actions, but it cannot
choose hazards, providers, sources, or branch plans.

The two branches run sequentially through the default five-step source-backed flow.
They share the request-wide tool budget, consume at most ten trusted tool calls, and
perform no branch interpretation, planning, review/replanning, visual-model work, or
model-backed specialist findings. A failed branch retains its typed result and does
not prevent the remaining branch from running while budget remains.

Worldwide, multiple-country, ambiguous-geography, three-or-more-hazard, admitted
multimodal, and explicit historical/date-range two-hazard requests fail closed with
the existing typed limitation or clarification behavior. A case response does not
promote either branch event to a top-level selected event.

The case renderer deterministically combines grounded branch reports and applies only
the maintained compound-hazard correlation rules. A spatiotemporal association is not
causation; unsupported pairs and insufficient evidence remain explicit.

## Operator actions

The interpretation response may include up to four exact IDs from the
application-owned Operator Agent v1 vocabulary. The model can request UI state
changes such as opening a panel, setting a display window, or showing a known map
layer, but it cannot provide arbitrary operations, URLs, providers, or arguments.
Deterministic application policy validates the IDs and resolves them into typed
responses; the frontend applies only automatic actions after the response passes
the same bounded consistency checks.

Creating a persistent Incident Watch is a confirmation-required proposal. It is
resolved only from a canonical supported disaster task and an exact country or
worldwide scope, with one of the supported refresh intervals. The frontend makes
no persistence request until the operator confirms the proposal. Operator action
proposals are request-scoped and are not replayed from historical conversation
payloads as executable instructions; older payloads decode with no actions.

The runtime validates the initial plan, executes its pre-composition steps, and
then performs an application-owned evidence-sufficiency assessment. The
assessment has one of three stable states: `sufficient`,
`followup_available`, or `terminal_gap`. It reports bounded gap codes rather than
provider or model prose. Composition is always the final step of a validated
trusted disaster plan and is not available to the review model as a way to skip
evidence stages.

At most one follow-up can be executed for a request. Production policy can offer
only a retry of event discovery when no event was established and a retryable
provider issue was admitted, or a retry of situation evidence when a selected
event exists and a retryable provider issue was admitted. The event retry reruns
its dependent situation retrieval and reconciliation; the situation retry reruns
retrieval and reconciliation. Empty successful lookups, non-retryable issues,
unsupported roles, missing configuration, and ordinary capability gaps do not
create follow-up options. The model can select only an exact option ID supplied
by the application; it cannot provide a provider, URL, tool, argument, or plan.
Invalid, failed, or unavailable model review safely finishes with the already
admitted evidence. Counters and specialist budgets continue across both phases.

After a follow-up, the application reassesses sufficiency without permitting a
second replan. A failed retry retains first-pass evidence and the final report
preserves its partial or degraded status.

When admitted multimodal assets exist, the runtime can insert visual analysis and
Common Operational Picture steps before composition.

Response localization and contextual-media discovery keep their user-facing
fallback behavior. Failures emit a typed diagnostic, a structured log entry, and a
low-cardinality metric. User responses do not expose internal exception details.

## Execution limits

A request has these limits:

- 8 plan steps
- 12 tool calls
- 4 model operations
- 2 specialist-model calls when specialist rollout is enabled
- 1 replan decision

The one replan decision is a single application-authorized follow-up selection;
it does not reset the tool, model, or specialist counters.

Specialist-model calls have separate accounting from interpretation, planning,
review, localization, and visual-model calls. See
[specialist-agents.md](specialist-agents.md) for roles, handoffs, validation, and
the optional model-backed path.

The runtime does not construct another text model or a parallel Ollama worker.
Request state carries the remaining specialist budget. Each execution checks that
budget, so repeated composition cannot reset the two-call limit.

Trusted built-in workflow tools can appear only once in a validated plan.

Each request also carries a non-persisted deterministic decision trace. It records
stable lifecycle events such as task and plan validation, tool outcomes,
sufficiency assessments, review decisions, follow-up selection or rejection,
composition, and termination. It contains no raw prompts, chain-of-thought,
provider payloads, or unrestricted provider text. A pure replay validator can
reconstruct the decision sequence and rejects multiple replans, out-of-order or
duplicate composition, events after termination, and represented budget
violations. Replay validates decisions; it does not replay provider I/O.

The runtime does not allow:

- recursion or autonomous workers
- arbitrary code or command execution
- dynamic imports
- arbitrary filesystem access
- model-selected providers or URLs
- generated SQL
- unrestricted network access

## Evidence and authority

The request workspace holds selected identities, provider observations,
reconciled state, gaps, conflicts, and typed analytical artifacts. Distinguish
verified, preliminary, disputed, estimated, and hypothesized claims. The
registry sets source scope and authority. Model output, source candidates,
and multimodal artifacts cannot promote themselves to current facts.

## Coordination

Specialist coordination is bounded, request-scoped, and non-authoritative.
Typed handoffs, provenance, declared ownership, and existing permissions are
required; invalid coordination retains the single-supervisor result. See
[specialist-agents.md](specialist-agents.md) for the current roles, limits,
deterministic baseline, and draft-validation rules.

## State

| State | Lifetime and authority |
| --- | --- |
| Transcript | Durable message IDs, roles, text, timestamps, and versioned assistant payloads. Conversation deletion atomically removes the transcript and dependent memory. |
| Conversational context | Up to eight whole messages and 6,000 characters for applicable general-model requests. User turns can resolve referential follow-ups. Assistant text carries no disaster authority. |
| Historical memory | Optional event references enabled by `LONG_TERM_MEMORY_ENABLED`. Recall provides non-authoritative context. |
| Investigation workspace | Plans, evidence, handoffs, findings, and observations live for the current request. |
| Operational evidence | Retained provider snapshots, normalized observations, and versioned event state keep their own source authority. |

[Historical memory](memory.md) · [Operational runbook](operations/runbook.md)
