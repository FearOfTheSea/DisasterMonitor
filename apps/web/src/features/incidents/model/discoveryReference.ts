export function isDiscoveryScanId(id: string) {
  return /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id);
}

/** The extraction ID is local to a scan and can itself contain a colon. */
export function discoveryReference(identifier: string) {
  const match = /^discovery:([^:]+):(.+)$/.exec(identifier);
  if (!match || !isDiscoveryScanId(match[1])) return undefined;
  return { scanId: match[1].toLowerCase(), localId: match[2] };
}

export function matchesDiscoveryReference(requested: string, returned: string) {
  if (requested === returned) return true;
  if (!requested.startsWith('discovery:')) return false;
  const reference = discoveryReference(returned);
  if (!reference) return false;
  const expected = discoveryReference(requested);
  // Older bookmarks name just the extraction ID. The API resolves ambiguous
  // matches before returning a scan-qualified reference.
  return expected
    ? reference.scanId === expected.scanId && reference.localId === expected.localId
    : reference.localId === requested;
}
