import { cleanup, render, screen } from '@testing-library/react';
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
