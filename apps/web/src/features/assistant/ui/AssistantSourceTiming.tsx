import type { EvidenceTimelineEntry } from '@/shared/types/assistant';
import type { SourceResponse } from '@/shared/api/generated/assistant';
import { formatTime } from '@/shared/model/localTime';
import { DataAgeBadge } from '@/shared/ui/DataAgeBadge';

function publication(source: SourceResponse) {
  if (!source.published_at || source.publication_precision === 'unknown')
    return 'Unknown';
  if (source.publication_precision === 'day')
    return source.published_at.slice(0, 10) + ' (date only)';
  return formatTime(source.published_at);
}

function exactSourceClock(source: SourceResponse) {
  return (
    source.updated_at ??
    (source.publication_precision === 'day' ||
    source.publication_precision === 'unknown'
      ? null
      : source.published_at)
  );
}

export function AssistantSourceBadge({
  source,
  state,
}: {
  source: SourceResponse;
  state?: string;
}) {
  const clock = exactSourceClock(source);
  if (clock)
    return (
      <DataAgeBadge
        kind="source"
        timestamp={clock}
        ageSeconds={source.source_age_seconds}
        state={state}
        label={
          source.source_age_seconds != null
            ? 'Age at retrieval'
            : source.updated_at
              ? 'Updated'
              : 'Published'
        }
      />
    );
  if (source.publication_precision === 'day' && source.published_at)
    return (
      <span
        className={`data-age-badge${state === 'degraded' ? ' data-age-badge-stale' : ''}`}
        data-age-kind="source"
      >
        <strong>Published</strong>
        <time dateTime={source.published_at.slice(0, 10)}>{publication(source)}</time>
      </span>
    );
  return (
    <DataAgeBadge kind="retrieved" timestamp={source.retrieved_at} state={state} />
  );
}

export function AssistantSourceTimes({ source }: { source: SourceResponse }) {
  return (
    <>
      <small>
        Published: {publication(source)}
        {source.updated_at && <> · Updated: {formatTime(source.updated_at)}</>}
        {' · '}Retrieved: {formatTime(source.retrieved_at)}
      </small>
      {source.source_age_seconds != null && exactSourceClock(source) && (
        <AssistantSourceBadge source={source} />
      )}
    </>
  );
}

export function TimelineHeading({ entry }: { entry: EvidenceTimelineEntry }) {
  const { source, title, event_type, occurred_at } = entry;
  const reportSource = event_type === 'situation_report' ? source : null;
  // A situation report uses the source's effective clock for sorting.
  // Its badge below already shows date-only publication or retrieval.
  const showClock = !reportSource || Boolean(exactSourceClock(reportSource));
  const label =
    reportSource && !reportSource.updated_at && title === 'Situation report updated'
      ? 'Situation report'
      : title;
  return (
    <>
      <strong>{label}</strong>
      {showClock && <time dateTime={occurred_at}>{formatTime(occurred_at)}</time>}
    </>
  );
}
