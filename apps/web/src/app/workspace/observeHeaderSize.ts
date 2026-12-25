// The map and reading panes share the remaining space when navigation wraps.
export function observeHeaderSize(header: HTMLElement | null) {
  const shell = header?.parentElement;
  if (!header || !shell || typeof ResizeObserver === 'undefined') return;
  const observer = new ResizeObserver(() => {
    shell.style.setProperty('--header-height', `${header.offsetHeight}px`);
  });
  observer.observe(header);
  return () => {
    observer.disconnect();
    shell.style.removeProperty('--header-height');
  };
}
