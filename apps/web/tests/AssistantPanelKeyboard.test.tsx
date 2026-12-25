import { act, cleanup, render, screen } from '@testing-library/react';
import { useState } from 'react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

import { AssistantPanel } from '@/features/assistant/ui/AssistantPanel';

afterEach(cleanup);

it('focuses the question on first open and dismisses with Escape without submitting', async () => {
  const user = userEvent.setup();
  const onClose = vi.fn();
  const onSubmit = vi.fn();
  render(
    <AssistantPanel
      messages={[]}
      status="idle"
      error={null}
      onSubmit={onSubmit}
      onClear={vi.fn()}
      onClose={onClose}
      focusToken={0}
    />,
  );
  const question = screen.getByRole('textbox', { name: 'Question' });
  expect(question).toHaveFocus();
  await user.keyboard('Draft{Escape}');
  expect(question).toHaveValue('Draft');
  expect(onClose).toHaveBeenCalledOnce();
  expect(onSubmit).not.toHaveBeenCalled();
});

it('keeps a newer event question if a previous submission completes after navigation', async () => {
  const user = userEvent.setup();
  let complete!: (submitted: boolean) => void;
  const pending = new Promise<boolean>((resolve) => {
    complete = resolve;
  });
  function Workspace() {
    const [draft, setDraft] = useState('First question');
    const [event, setEvent] = useState(1);
    return (
      <>
        <button
          onClick={() => {
            setDraft('Next event question');
            setEvent(2);
          }}
        >
          Ask about another event
        </button>
        <AssistantPanel
          key={event}
          draft={draft}
          onDraftChange={setDraft}
          messages={[]}
          status={event === 1 ? 'idle' : 'loading'}
          error={null}
          onSubmit={() => pending}
          onClear={vi.fn()}
          focusToken={event}
        />
      </>
    );
  }
  render(<Workspace />);
  await user.click(screen.getByRole('button', { name: 'Ask assistant' }));
  await user.click(screen.getByRole('button', { name: 'Ask about another event' }));
  await act(async () => complete(true));
  const question = screen.getByRole('textbox', { name: 'Question' });
  expect(question).toHaveValue('Next event question');
  expect(question).toHaveFocus();
  expect(question).toHaveAttribute('readonly');
});

it('starts each response timer at zero and avoids announcing every tick', () => {
  vi.useFakeTimers();
  try {
    const props = { messages: [], error: null, onSubmit: vi.fn(), onClear: vi.fn() };
    const { rerender } = render(<AssistantPanel {...props} status="loading" />);
    expect(screen.getByRole('status')).toHaveTextContent('Preparing answer…');
    expect(screen.queryByText('Suggested questions')).toBeNull();
    act(() => vi.advanceTimersByTime(7000));
    expect(screen.getByText('7s elapsed')).toHaveAttribute('aria-hidden', 'true');
    rerender(<AssistantPanel {...props} status="idle" />);
    rerender(<AssistantPanel {...props} status="loading" />);
    expect(screen.getByRole('status')).toHaveTextContent('0s elapsed');
  } finally {
    vi.useRealTimers();
  }
});

it('keeps the keyboard in the composer when a rejected question can be retried', async () => {
  const user = userEvent.setup();
  const submit = vi.fn().mockResolvedValue(false);
  render(
    <AssistantPanel
      status="idle"
      messages={[]}
      error={null}
      onSubmit={submit}
      onClear={vi.fn()}
    />,
  );
  const field = screen.getByRole('textbox', { name: 'Question' });
  await user.type(field, 'What happened?');
  await user.tab();
  await user.tab();
  await user.keyboard('{Enter}');
  expect(submit).toHaveBeenCalledOnce();
  expect(field).toHaveValue('What happened?');
  expect(field).toHaveFocus();
});
