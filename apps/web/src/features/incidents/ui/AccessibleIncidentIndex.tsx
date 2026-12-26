import { incidentIdentity } from '@/features/incidents/model/incidentIdentity';
import { timeWithFallback } from '@/shared/model/localTime';
import {
  ActiveIncident,
  displayActiveIncidentCountry,
  newsLeadTime,
} from '@/features/incidents/model/activeIncidents';
import {
  activityStatusLabel,
  AUTHORITY_LABELS,
  disasterLabel,
  incidentDateOnly,
  severityLabel,
} from '@/features/incidents/ui/incidentPresentation';

const formatTime = timeWithFallback('Unknown');

type AccessibleIncidentIndexProps = {
  incidents: ActiveIncident[];
  retrievedAt: string;
};

export function AccessibleIncidentIndex({
  incidents,
  retrievedAt,
}: AccessibleIncidentIndexProps) {
  return (
    <details className="incident-text-view">
      <summary>Text and print view</summary>
      <p>
        Hazard, activity, severity, authority, and source tier are written out so the
        distinctions do not depend on map color.
      </p>
      <div className="incident-text-table-wrap">
        <table aria-label="Text incident representation">
          <caption>Incident snapshot retrieved {formatTime(retrievedAt)}</caption>
          <thead>
            <tr>
              <th scope="col">Incident</th>
              <th scope="col">Hazard</th>
              <th scope="col">Activity</th>
              <th scope="col">Severity</th>
              <th scope="col">Authority</th>
              <th scope="col">Source tier</th>
              <th scope="col">Occurred</th>
            </tr>
          </thead>
          <tbody>
            {incidents.map((incident) => (
              <tr key={incidentIdentity(incident)}>
                <th scope="row">{displayActiveIncidentCountry(incident)}</th>
                <td>{disasterLabel(incident.disaster)}</td>
                <td>{activityStatusLabel(incident.activity_status)}</td>
                <td>{severityLabel(incident)}</td>
                <td>{AUTHORITY_LABELS[incident.source_authority]}</td>
                <td>
                  {incident.provider_tier === 'primary' ? 'Primary' : 'Secondary'}
                </td>
                <td>
                  {newsLeadTime(incident)?.kind === 'observed'
                    ? 'Event time unknown; first observed '
                    : incident.event_time_basis === 'unknown' ||
                        (!incident.event_time && incident.source.published_at)
                      ? 'Event time unknown; published '
                      : ''}
                  {incidentDateOnly(incident) ??
                    formatTime(
                      incident.event_time ??
                        incident.source.published_at ??
                        newsLeadTime(incident)?.value ??
                        null,
                    )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}
