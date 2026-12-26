import { formatCalendarPeriod } from '@/shared/model/calendarPeriod';
import { formatTime } from '@/shared/model/localTime';
import type { SelectedEvent } from '@/shared/types/assistant';

export function formatSelectedEventTime(event: SelectedEvent) {
  const {
    event_time: start,
    event_time_end: end,
    event_time_precision: precision,
  } = event;
  if (!start) return 'Event time unresolved';
  if (precision === 'range') return formatCalendarPeriod(start, end);
  if (precision === 'day') return start.slice(0, 10) + ' (date only)';
  if (precision === 'week')
    return end
      ? `${start.slice(0, 10)} to ${end.slice(0, 10)} (exact date unresolved)`
      : 'Period unresolved';
  return formatTime(start);
}
