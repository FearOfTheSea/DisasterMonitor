/** Keep malformed source timestamps visible for inspection. */
export function formatTime(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

export function timeWithFallback(missing: string) {
  return (value: string | null | undefined) => (value ? formatTime(value) : missing);
}
