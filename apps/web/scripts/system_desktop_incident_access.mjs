/** Exercise real layout and input; a DOM-only component test cannot detect clipping. */
export async function exerciseDesktopIncidentAccess(page, eventButtonName) {
  await checkIncidentPrint(page);
  for (const viewport of [
    { width: 714, height: 676 },
    { width: 1280, height: 900 },
    { width: 1280, height: 650 },
  ]) {
    await page.setViewportSize(viewport);
    const actual = await page.locator('html').evaluate((element) => ({
      width: element.clientWidth,
      height: element.clientHeight,
    }));
    if (actual.width !== viewport.width || actual.height !== viewport.height) {
      throw new Error(`Requested viewport was not applied: ${JSON.stringify(actual)}.`);
    }
    const listHeight = await page
      .locator('.active-incidents-scroll')
      .evaluate((element) => element.clientHeight);
    if (listHeight < 1) {
      throw new Error(
        `Event list has no height at ${viewport.width}×${viewport.height}.`,
      );
    }
    const eventButton = page.getByRole('button', { name: eventButtonName });
    await eventButton.click();
    await page
      .getByRole('button', { name: /Back to events$/ })
      .waitFor({ state: 'visible' });
    if (viewport.height === 650) {
      const readable = await page.locator('.selected-event-pane').evaluate((pane) => {
        const header = pane.querySelector('.selected-event-header');
        const context = document.createElement('p');
        context.className = 'event-source-location';
        context.textContent =
          'Regional flood report covering multiple districts '.repeat(14);
        header.append(context);
        try {
          const body = pane
            .querySelector('.selected-event-body')
            .getBoundingClientRect();
          return body.height >= 180 && body.bottom <= window.innerHeight + 1;
        } finally {
          context.remove();
        }
      });
      if (!readable) throw new Error('Long report pushed Evidence outside the window.');
    }
    await page.getByRole('button', { name: /Back to events$/ }).click();
    await eventButton.press('Enter');
    await page
      .getByRole('button', { name: /Back to events$/ })
      .waitFor({ state: 'visible' });
    await page.getByRole('button', { name: /Back to events$/ }).click();
  }
}

async function checkIncidentPrint(page) {
  await page.emulateMedia({ media: 'print' });
  try {
    const printable = await page.locator('.incident-text-view').evaluate((details) => {
      const rows = details.querySelectorAll('tbody tr');
      const last = rows[rows.length - 1]?.getBoundingClientRect();
      if (
        !details.clientHeight ||
        !last?.height ||
        last.right > document.documentElement.clientWidth + 1
      )
        return false;
      for (let parent = details; parent; parent = parent.parentElement) {
        if (
          getComputedStyle(parent).overflowY !== 'visible' &&
          parent.scrollHeight > parent.clientHeight + 1
        )
          return false;
      }
      return true;
    });
    if (!printable) throw new Error('The incident print view hides or clips records.');
  } finally {
    await page.emulateMedia({ media: 'screen' });
  }
}
