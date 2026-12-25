import { useLayoutEffect, useRef } from 'react';

export function useReportingPageFocus(
  count: number,
  loading: boolean,
  error: string | null,
) {
  const list = useRef<HTMLDivElement>(null);
  const alert = useRef<HTMLParagraphElement>(null);
  const request = useRef<{ button: HTMLButtonElement; start: number } | null>(null);

  useLayoutEffect(() => {
    if (loading) return;
    const pending = request.current;
    request.current = null;
    if (!pending) return;
    const { button, start } = pending;
    // Removing the final page button leaves focus on the document body.
    if (
      document.activeElement !== button &&
      (button.isConnected || document.activeElement !== document.body)
    )
      return;
    if (error) alert.current?.focus();
    else if (count > start) {
      const first = list.current?.children.item(start);
      if (first instanceof HTMLElement) first.focus();
    }
  }, [count, loading, error]);

  function loadMore(button: HTMLButtonElement, load: () => void) {
    if (loading) return;
    if (document.activeElement === button) request.current = { button, start: count };
    load();
  }

  return { list, alert, loadMore };
}
