import { formatTime } from '@/shared/model/localTime';
import { COVERAGE_LABELS } from '@/shared/model/hazards';
import { HAZARD_OPTIONS, sourceTimestamp } from './incidentPresentation';
import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  DisasterIncidentCoverage,
  DisasterType,
  IncidentCoverageState,
} from '@/features/incidents/model/activeIncidents';
import { DataAgeBadge } from '@/shared/ui/DataAgeBadge';

// A retrieval timestamp breaks ties but cannot establish publication time.
function evidenceTime(source: ActiveIncident['source']) {
  const value = source.updated_at ?? source.published_at;
  return value ? Date.parse(value) : -Infinity;
}

function latestEvidence(records: ActiveIncident[]) {
  const latest = new Map<string, ActiveIncident>();
  for (const record of records) {
    const source = record.source;
    const previous = latest.get(source.source_id)?.source;
    if (
      !previous ||
      evidenceTime(source) > evidenceTime(previous) ||
      (evidenceTime(source) === evidenceTime(previous) &&
        Date.parse(source.retrieved_at) > Date.parse(previous.retrieved_at))
    ) {
      latest.set(source.source_id, record);
    }
  }
  return [...latest.values()];
}

function SourceAge({ record }: { record: ActiveIncident }) {
  const { source } = record;
  const timestamp = sourceTimestamp(record);
  const dateOnly =
    !source.updated_at && source.published_at && source.publication_precision === 'day';
  return (
    <div className="coverage-source-age">
      <small>
        {source.source_id} · {timestamp.label}:{' '}
        {dateOnly
          ? `${timestamp.value.slice(0, 10)} (date only)`
          : formatTime(timestamp.value)}
      </small>
      {!dateOnly &&
      source.source_age_seconds != null &&
      (source.updated_at || source.published_at) ? (
        <DataAgeBadge
          kind="source"
          label="Age at retrieval"
          timestamp={timestamp.value}
          ageSeconds={source.source_age_seconds}
        />
      ) : null}
    </div>
  );
}

function coverageFor(
  snapshot: ActiveIncidentsSnapshot,
  disaster: DisasterType,
): DisasterIncidentCoverage {
  return (
    snapshot.coverage.find((item) => item.disaster === disaster) ?? {
      disaster,
      state: 'unavailable',
      incident_count: 0,
      providers: [],
      detail: 'The API returned no coverage result for this disaster.',
    }
  );
}

export function coverageGap(snapshot: ActiveIncidentsSnapshot, hazard?: DisasterType) {
  const hazards = hazard ? [hazard] : HAZARD_OPTIONS.map(({ value }) => value);
  const states = hazards.map((value) => coverageFor(snapshot, value).state);
  if (states.every((state) => state === 'unavailable')) return 'unavailable';
  if (states.some((state) => state === 'degraded' || state === 'unavailable'))
    return 'partial';
}

function CoverageStatusIcon({ state }: { state: IncidentCoverageState }) {
  if (state === 'events_found') {
    return (
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="7" />
        <path d="m4.5 8.1 2.1 2.1 4.9-4.9" />
      </svg>
    );
  }
  if (state === 'no_matching_records') {
    return (
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="7" />
        <path d="M4.5 8h7" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M8 1.5 15 14H1Z" />
      <path d="M8 5v4.5M8 12h.01" />
    </svg>
  );
}

export function IncidentCoverageStatus({
  snapshot,
  label = 'View coverage',
}: {
  snapshot: ActiveIncidentsSnapshot;
  label?: string;
}) {
  const partial = snapshot.coverage.some(
    (item) => item.state === 'degraded' || item.state === 'unavailable',
  );
  const notices = [
    ...new Set([...(snapshot.historical_limitations ?? []), ...snapshot.warnings]),
  ];
  const checkedProviderCount = new Set(
    snapshot.coverage.flatMap((item) => item.providers),
  ).size;

  return (
    <section className="incident-coverage-status" aria-labelledby="coverage-heading">
      <details className="coverage-disclosure">
        <summary>
          <span>
            {checkedProviderCount} source provider
            {checkedProviderCount === 1 ? '' : 's'} checked
          </span>
          <strong>{label}</strong>
        </summary>
        <div className="coverage-heading-row">
          <div>
            <h3 id="coverage-heading">Source coverage</h3>
            <p className="incident-retrieval-time">
              Last checked:{' '}
              <time dateTime={snapshot.retrieved_at}>
                {formatTime(snapshot.retrieved_at)}
              </time>
            </p>
            <DataAgeBadge
              kind="projection"
              timestamp={snapshot.retrieved_at}
              label="Projection snapshot"
            />
          </div>
          {partial ? <span className="incident-partial">Some gaps</span> : null}
        </div>
        <div className="incident-coverage-grid">
          {HAZARD_OPTIONS.map((definition) => {
            const coverage = coverageFor(snapshot, definition.value);
            const sourceRecords = snapshot.incidents.filter(
              (incident) => incident.disaster === definition.value,
            );
            return (
              <article
                key={definition.value}
                className={`coverage-item coverage-item-${coverage.state}`}
                data-testid="incident-coverage"
              >
                <div>
                  <strong>{definition.label}</strong>
                  <span className={`coverage-state coverage-${coverage.state}`}>
                    <CoverageStatusIcon state={coverage.state} />
                    {COVERAGE_LABELS[coverage.state]}
                  </span>
                </div>
                <small>{coverage.detail}</small>
                <small>
                  Providers:{' '}
                  {coverage.providers.length > 0
                    ? coverage.providers.join(', ')
                    : 'No providers reported'}
                </small>
                {latestEvidence(sourceRecords).map((record) => (
                  <SourceAge key={record.source.source_id} record={record} />
                ))}
              </article>
            );
          })}
        </div>
        {notices.length > 0 ? (
          <section
            className="incident-warnings"
            aria-labelledby="incident-warnings-heading"
          >
            <h3 id="incident-warnings-heading">Retrieval warnings</h3>
            <p>
              Provider notices describe coverage limits; they are not disaster claims.
            </p>
            <ul>
              {notices.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </section>
        ) : null}
      </details>
    </section>
  );
}
