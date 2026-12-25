import { expect } from '@playwright/test';

// Text-only resize also needs to cover labels whose font size is set in px.
async function doubleText(page, scope) {
  await page.evaluate(async (selector) => {
    await document.fonts.ready;
    const nodes = [...document.querySelectorAll(selector)].flatMap((root) => [
      root,
      ...root.querySelectorAll('*'),
    ]);
    const sizes = nodes.map((node) => parseFloat(getComputedStyle(node).fontSize));
    nodes.forEach((node, index) =>
      node.style.setProperty('font-size', sizes[index] * 2 + 'px', 'important'),
    );
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)),
    );
  }, scope);
}

async function checkWidth(page, scope) {
  const overflows = await page.evaluate((selector) => {
    const roots = [
      document.documentElement,
      document.querySelector('.app-shell'),
      ...document.querySelectorAll(selector),
    ];
    return roots
      .flatMap((root) => [
        root,
        ...(root.matches(selector) ? root.querySelectorAll('*') : []),
      ])
      .filter((node) => node.clientWidth && node.scrollWidth > node.clientWidth + 2)
      .map((node) => node.className || node.tagName);
  }, scope);
  expect(
    overflows,
    `Text or controls clipped at ${page.viewportSize().width}px`,
  ).toEqual([]);
}

async function tabUntil(page, target, reverse = false) {
  for (let step = 0; step < 65; step++) {
    if (await target.evaluate((node) => document.activeElement === node)) return;
    await page.keyboard.press(reverse ? 'Shift+Tab' : 'Tab');
  }
  throw new Error(`Keyboard cannot reach ${target}`);
}

export async function exerciseTextResize(context, url) {
  for (const width of [320, 390, 1280]) {
    const page = await context.newPage();
    try {
      await page.setViewportSize({ width, height: 844 });
      await page.goto(url, { waitUntil: 'domcontentloaded' });
      const button = (name) => page.getByRole('button', { name, exact: true });
      const explore = button('Explore');
      const event = button('Focus Thailand on map');
      const pane = page.locator('.selected-event-pane');
      await event.waitFor();
      await explore.focus();
      await page.keyboard.press('Enter');
      const controls =
        '.discovery-scan-controls, .incident-query-controls, .incident-search';
      await doubleText(page, controls);
      await checkWidth(page, controls);
      await tabUntil(page, event);
      await page.keyboard.press('Enter');
      await expect(
        pane.getByRole('heading', { name: 'Flood', exact: true }),
      ).toBeFocused();
      const source = pane.getByRole('link', {
        name: /Lower Mekong flood fixture source record/,
      });
      await tabUntil(page, source);
      await expect(source).toHaveAttribute(
        'href',
        'https://example.test/system-active-flood',
      );
      const times = pane.locator('time');
      await expect(times.first()).toHaveAttribute('datetime', '2026-08-06T02:20:00Z');
      const before = await times.allTextContents();
      await doubleText(page, '.app-header, .selected-event-pane');
      await checkWidth(page, '.app-header, .selected-event-pane');
      await expect(pane.locator('.selected-event-header')).toHaveJSProperty(
        'scrollLeft',
        0,
      );
      for (const timestamp of await times.all()) {
        await timestamp.scrollIntoViewIfNeeded();
        await expect(timestamp).toBeInViewport();
      }
      const faq = button('FAQ');
      // Older checkouts expose the reading guide directly in the header.
      if (await faq.count()) {
        await tabUntil(page, faq, true);
        await page.keyboard.press('Enter');
        const question = page.getByText('How do I find an event?', { exact: true });
        await tabUntil(page, question);
        await page.keyboard.press('Enter');
        await expect(page.getByText(/Search by place or source/)).toBeVisible();
        await doubleText(page, '.faq-content');
        await checkWidth(page, '.app-header, .faq-content');
        await tabUntil(page, explore, true);
        await page.keyboard.press('Enter');
        await expect(source).toBeVisible();
        await expect(times).toHaveText(before);
        expect(new URL(page.url()).searchParams.get('i')).toBe('system-active-flood');
      }
    } finally {
      await page.close();
    }
  }
}
