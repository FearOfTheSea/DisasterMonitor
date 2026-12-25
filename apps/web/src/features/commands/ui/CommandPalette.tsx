'use client';

import {
  type KeyboardEvent as ReactKeyboardEvent,
  useImperativeHandle,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import type { OperatorCommand } from '@/features/commands/model/commandRegistry';

type CommandPaletteProps = {
  commands: readonly OperatorCommand[];
  ref?: React.Ref<CommandPaletteHandle>;
};

export type CommandPaletteHandle = { open: () => void };

function normalized(value: string): string {
  return value.trim().toLocaleLowerCase();
}

export function CommandPalette({ commands, ref }: CommandPaletteProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef<HTMLElement | null>(null);
  const filtered = useMemo(() => {
    const term = normalized(query);
    if (!term) return commands;
    return commands.filter((command) =>
      normalized([command.label, ...command.keywords].join(' ')).includes(term),
    );
  }, [commands, query]);

  const selected = activeIndex < filtered.length ? activeIndex : 0;
  const activeId = filtered.length ? `command-option-${selected}` : undefined;
  useEffect(() => {
    if (open && activeId) {
      document.getElementById(activeId)?.scrollIntoView?.({ block: 'nearest' });
    }
  }, [open, activeId, query]);

  function show() {
    restoreFocus.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setQuery('');
    setActiveIndex(0);
    setOpen(true);
  }

  useImperativeHandle(ref, () => ({ open: show }));

  function close() {
    setOpen(false);
    restoreFocus.current?.focus();
  }

  function execute(command: OperatorCommand) {
    command.execute();
    close();
  }

  useEffect(() => {
    function onShortcut(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLocaleLowerCase() === 'k') {
        event.preventDefault();
        if (document.querySelector('dialog[open]')) return;
        if (input.current) input.current.focus();
        else show();
      }
    }
    window.addEventListener('keydown', onShortcut);
    return () => window.removeEventListener('keydown', onShortcut);
  }, []);

  useEffect(() => {
    if (open) input.current?.focus();
  }, [open]);

  function onInputKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActiveIndex(filtered.length === 0 ? 0 : (selected + 1) % filtered.length);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveIndex(
        filtered.length === 0 ? 0 : (selected - 1 + filtered.length) % filtered.length,
      );
    } else if (event.key === 'Enter') {
      event.preventDefault();
      const command = filtered[activeIndex] ?? filtered[0];
      if (command) execute(command);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      close();
    }
  }

  function trapFocus(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
      return;
    }
    if (event.key !== 'Tab') return;
    event.preventDefault();
    if (document.activeElement === input.current) closeButton.current?.focus();
    else input.current?.focus();
  }

  return (
    <>
      <button
        type="button"
        className="command-palette-trigger"
        aria-label="Search commands"
        onClick={show}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="10.5" cy="10.5" r="6.5" />
          <path d="m16 16 4.5 4.5" />
        </svg>
        <span>Search</span> <kbd>⌘/Ctrl K</kbd>
      </button>
      {open ? (
        <div className="command-palette-backdrop">
          <div
            className="command-palette"
            role="dialog"
            aria-modal="true"
            aria-label="Command palette"
            onKeyDown={trapFocus}
          >
            <header>
              <label htmlFor="command-palette-search">Search commands</label>
              <button
                ref={closeButton}
                type="button"
                onClick={close}
                aria-label="Close command palette"
              >
                Escape
              </button>
            </header>
            <input
              id="command-palette-search"
              ref={input}
              role="combobox"
              aria-label="Search commands"
              aria-controls="command-palette-results"
              aria-expanded="true"
              aria-activedescendant={activeId}
              aria-autocomplete="list"
              placeholder="Type a command or location…"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setActiveIndex(0);
              }}
              onKeyDown={onInputKeyDown}
            />
            <div
              id="command-palette-results"
              role="listbox"
              aria-label="Matching commands"
            >
              {filtered.map((command, index) => (
                <button
                  type="button"
                  role="option"
                  tabIndex={-1}
                  id={`command-option-${index}`}
                  aria-label={command.label}
                  aria-selected={index === selected}
                  key={command.id}
                  onMouseMove={() => setActiveIndex(index)}
                  onClick={() => execute(command)}
                >
                  <span>{command.label}</span>
                  <small>{command.group}</small>
                </button>
              ))}
              {filtered.length === 0 ? (
                <p role="status">No registered commands match this query.</p>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
