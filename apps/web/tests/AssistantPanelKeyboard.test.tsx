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
