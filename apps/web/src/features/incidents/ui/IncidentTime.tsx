import type { ReactNode } from 'react';

// A period's lower bound is not an observed occurrence timestamp.
export function IncidentTime({
  value,
  precision,
  children,
}: {
  value?: string | null;
  precision?: string | null;
  children: ReactNode;
}) {
  if (!value || precision === 'range')
    return <span className="incident-period">{children}</span>;
  return (
    <time dateTime={precision === 'day' ? value.slice(0, 10) : value}>{children}</time>
  );
}
