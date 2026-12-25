import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ToolsMenu } from '@/app/workspace/ToolsMenu';

afterEach(() => cleanup());

describe('desktop Tools menu', () => {
  it('moves focus with keyboard controls and restores it on Escape', async () => {
    const user = userEvent.setup();
    render(<ToolsMenu onSelect={vi.fn()} />);

    const trigger = screen.getByRole('button', { name: 'Tools' });
    await user.click(trigger);
    expect(screen.getByRole('menuitem', { name: 'Field reports' })).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menuitem', { name: 'Workspace' })).toHaveFocus();
    await user.keyboard('{End}');
    expect(screen.getByRole('menuitem', { name: 'Maintenance' })).toHaveFocus();
    await user.keyboard('{Home}');
    expect(screen.getByRole('menuitem', { name: 'Field reports' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).not.toHaveAttribute('aria-controls');
  });

  it('opens at either end and tabs out in document order', async () => {
    const user = userEvent.setup();
    render(
      <>
        <button>Previous</button>
        <ToolsMenu onSelect={vi.fn()} />
        <button>Next</button>
      </>,
    );
    const trigger = screen.getByRole('button', { name: 'Tools' });
    trigger.focus();
    await user.keyboard('{ArrowUp}');
    expect(screen.getByRole('menu', { name: 'Tools' })).toBeVisible();
    expect(screen.getByRole('menuitem', { name: 'Maintenance' })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: 'Tab', shiftKey: true });
    expect(trigger).toHaveFocus();
    await user.tab({ shift: true });
    expect(screen.getByRole('button', { name: 'Previous' })).toHaveFocus();
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    await user.tab();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menuitem', { name: 'Field reports' })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: 'Tab' });
    expect(trigger).toHaveFocus();
    await user.tab();

    expect(screen.getByRole('button', { name: 'Next' })).toHaveFocus();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('selects a section and closes the menu', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<ToolsMenu onSelect={onSelect} />);

    await user.click(screen.getByRole('button', { name: 'Tools' }));
    await user.click(screen.getByRole('menuitem', { name: 'Workspace' }));

    expect(onSelect).toHaveBeenCalledWith('workspace');
    expect(screen.getByRole('button', { name: 'Tools' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });
});
