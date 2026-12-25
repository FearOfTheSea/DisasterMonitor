import { exerciseGroundImagery } from './system_ground_imagery.mjs';
import { exerciseDesktopIncidentAccess } from './system_desktop_incident_access.mjs';
import { exerciseResponsiveWorkspaces } from './system_responsive_workspaces.mjs';
import { spawn } from 'node:child_process';

import { chromium, expect } from '@playwright/test';

const stackProcess = spawn(
  'uv',
  ['run', '--project', '../api', 'python', '../../scripts/system_test_stack.py'],
  { cwd: process.cwd(), stdio: 'inherit' },
);

async function waitForApplication(url, timeoutMs = 120_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await applicationIsReady(url)) return;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

async function applicationIsReady(url) {
  try {
    return (await fetch(url)).ok;
  } catch {
    return false;
  }
}

function waitForProcessExit(process, timeoutMs) {
  if (process.exitCode !== null || process.signalCode !== null) {
    return Promise.resolve(true);
  }
  return new Promise((resolve) => {
    const onExit = () => {
      clearTimeout(timeout);
      resolve(true);
    };
    const timeout = setTimeout(() => {
      process.off('exit', onExit);
      resolve(false);
    }, timeoutMs);
    process.once('exit', onExit);
  });
}

async function stopStack() {
  if (stackProcess.exitCode !== null || stackProcess.signalCode !== null) {
    return;
  }
  if (process.platform === 'win32') {
    const taskkillProcess = spawn(
      'C:\\Windows\\System32\\taskkill.exe',
      ['/pid', String(stackProcess.pid), '/t', '/f'],
      {
        stdio: 'ignore',
        windowsHide: true,
      },
    );
    await waitForProcessExit(taskkillProcess, 10_000);
  } else {
    stackProcess.kill('SIGINT');
  }
  if (!(await waitForProcessExit(stackProcess, 10_000))) {
    stackProcess.kill('SIGKILL');
    await waitForProcessExit(stackProcess, 5_000);
  }
}

async function assertNoHorizontalOverflow(locator, label) {
  const overflow = await locator.evaluate((element) => ({
    clientWidth: element.clientWidth,
    scrollWidth: element.scrollWidth,
  }));
  if (overflow.scrollWidth > overflow.clientWidth + 1) {
    throw new Error(
      `${label} overflowed horizontally (${overflow.scrollWidth}px content in ${overflow.clientWidth}px).`,
    );
  }
}

let browser;
try {
  await waitForApplication('http://127.0.0.1:4173/');
  await waitForApplication('http://127.0.0.1:8787/api/v1/health');
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1536, height: 1024 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  const browserErrors = [];
  page.on('console', (message) => {
    if (message.type() === 'error') {
      browserErrors.push(`console: ${message.text()}`);
    }
  });
  page.on('pageerror', (error) => {
    browserErrors.push(`page: ${error.message}`);
  });
  await page.goto('http://127.0.0.1:4173/', { waitUntil: 'domcontentloaded' });
  await page.route('**/api/v1/ground-imagery/**', async (route) => {
    if (route.request().url().endsWith('/readiness')) {
      return route.fulfill({
        json: { state: 'credentials_required', detail: 'System fixture' },
      });
    }
    return route.fulfill({ json: {} });
  });
  if (
    page.url() !== 'http://127.0.0.1:4173/' ||
    (await page.title()) !== 'Disaster Monitor'
  ) {
    throw new Error('The rendered page identity did not match Disaster Monitor.');
  }
  await page.getByLabel('Active incidents monitoring').waitFor();
  if (process.env.SYSTEM_TEST_DESKTOP_ONLY !== '1') {
    await exerciseResponsiveWorkspaces(page);
  }
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  if (
    (await page
      .getByRole('button', { name: 'Layers', exact: true })
      .getAttribute('aria-expanded')) !== 'false'
  ) {
    throw new Error(
      'The expanded Layers control could not be dismissed by clicking it.',
    );
  }
  await page.setViewportSize({ width: 900, height: 768 });
  const headerAction = page.getByRole('button', { name: 'Ask a question' });
  const headerActionBox = await headerAction.boundingBox();
  if (!headerActionBox || headerActionBox.x + headerActionBox.width > 900) {
    throw new Error(
      'The assistant header action was clipped at a desktop width of 900px.',
    );
  }
  await page.getByText('Map position', { exact: true }).click();
  const mapPositionBox = await page.locator('.map-overlay').boundingBox();
  const displayTimeBox = await page.locator('.map-display-time').boundingBox();
  if (
    mapPositionBox &&
    displayTimeBox &&
    mapPositionBox.x < displayTimeBox.x + displayTimeBox.width &&
    displayTimeBox.x < mapPositionBox.x + mapPositionBox.width &&
    mapPositionBox.y < displayTimeBox.y + displayTimeBox.height &&
    displayTimeBox.y < mapPositionBox.y + mapPositionBox.height
  ) {
    throw new Error('Map position obscured the display-time controls at 900px.');
  }
  await page.getByText('Map position', { exact: true }).click();
  await page.setViewportSize({ width: 1536, height: 1024 });
  await page.getByRole('button', { name: 'Tools', exact: true }).click();
  await page.keyboard.press('ArrowDown');
  if (
    !(await page
      .getByRole('menuitem', { name: 'Workspace' })
      .evaluate((element) => element === document.activeElement))
  ) {
    throw new Error('The Tools menu did not move focus with ArrowDown.');
  }
  await page.keyboard.press('Escape');
  const mapViewport = await page.locator('.ol-viewport').elementHandle();
  await page.getByRole('button', { name: 'Sources', exact: true }).click();
  await page.locator('.source-catalog-card').first().waitFor();
  const sourceScroll = page.locator('.source-catalog-scroll');
  const savedScroll = await sourceScroll.evaluate((element) => {
    element.scrollTop = 300;
    return element.scrollTop;
  });
  await page.getByRole('button', { name: 'Explore', exact: true }).click();
  if (!mapViewport || !(await mapViewport.evaluate((element) => element.isConnected))) {
    throw new Error('Workspace navigation recreated the map.');
  }
  await page.getByRole('button', { name: 'Sources', exact: true }).click();
  await page.locator('.source-catalog-card').first().waitFor();
  if (savedScroll > 0) {
    await page.waitForFunction(
      (expected) =>
        document.querySelector('.source-catalog-scroll')?.scrollTop === expected,
      savedScroll,
    );
  }
  await page.getByRole('button', { name: 'Explore', exact: true }).click();
  await page.goBack();
  await page.locator('.source-catalog-card').first().waitFor();
  await page.goForward();
  await page.getByLabel('Active incidents monitoring').waitFor();
  await page.getByText('Coverage & limitations', { exact: true }).click();
  const incidentFixtures = [
    {
      coverageLabel: 'Earthquake',
      location: 'Aleutian earthquake fixture, United States',
      country: 'United States',
      focusedCoordinate: /52\.00,\s*-170\.00/,
    },
    {
      coverageLabel: 'Flood',
      location: 'Lower Mekong flood fixture',
      country: 'Thailand',
      focusedCoordinate: /15\.00,\s*105\.00/,
      coverageState: 'Degraded',
    },
    {
      coverageLabel: 'Wildfire',
      location: 'Equatorial wildfire perimeter fixture',
      country: 'Brazil',
      focusedCoordinate: /-10\.00,\s*-55\.00/,
    },
    {
      coverageLabel: 'Landslide',
      location: 'Taiwan landslide fixture',
      country: 'Taiwan',
      focusedCoordinate: /23\.50,\s*121\.00/,
    },
    {
      coverageLabel: 'Tropical cyclone',
      location: 'Western Pacific cyclone track fixture, Philippines',
      country: 'Philippines',
      focusedCoordinate: /20\.00,\s*150\.00/,
    },
    {
      coverageLabel: 'Volcanic eruption',
      location: 'East African volcanic eruption fixture',
      country: 'Tanzania',
      focusedCoordinate: /-3\.00,\s*36\.00/,
    },
  ];
  for (const fixture of incidentFixtures) {
    await page
      .locator('.incident-list')
      .getByText(fixture.location, { exact: true })
      .waitFor({ timeout: 30_000 });
    const coverage = page
      .getByTestId('incident-coverage')
      .filter({ hasText: fixture.coverageLabel });
    await coverage.getByText(fixture.coverageLabel, { exact: true }).waitFor();
    await coverage
      .getByText(fixture.coverageState ?? 'Events found', { exact: true })
      .waitFor();
  }
  await page
    .getByText('Flood fixture coverage is intentionally degraded.', { exact: true })
    .waitFor();
  await page.getByText('Coverage & limitations', { exact: true }).click();
  await page.evaluate(() => {
    const rail = document.querySelector('.active-incidents-scroll');
    if (rail) rail.scrollTop = 0;
  });
  await exerciseDesktopIncidentAccess(page, 'Focus United States on map');
  await page.setViewportSize({ width: 1536, height: 1024 });
  await page.getByRole('button', { name: 'Focus United States on map' }).click();
  await page.getByRole('button', { name: 'Find imagery', exact: true }).click();
  await page.getByRole('button', { name: 'Return to event' }).click();
  await page.getByRole('button', { name: 'Back to events' }).click();
  const initialScreenshotPath = process.env.SYSTEM_TEST_INITIAL_SCREENSHOT;
  if (initialScreenshotPath) {
    await page.screenshot({ path: initialScreenshotPath, fullPage: false });
  }
  const initialMobileScreenshotPath = process.env.SYSTEM_TEST_INITIAL_MOBILE_SCREENSHOT;
  if (initialMobileScreenshotPath) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: initialMobileScreenshotPath, fullPage: false });
    await page.setViewportSize({ width: 1536, height: 1024 });
    await page.evaluate(() => {
      window.scrollTo(0, 0);
      const rail = document.querySelector('.active-incidents-scroll');
      if (rail) rail.scrollTop = 0;
    });
  }
  const drawerScreenshotPath = process.env.SYSTEM_TEST_DRAWER_SCREENSHOT;
  if (drawerScreenshotPath) {
    await page.getByRole('button', { name: 'Ask a question' }).click();
    await page.screenshot({ path: drawerScreenshotPath, fullPage: false });
    await page
      .getByRole('complementary', { name: 'Disaster Monitor assistant' })
      .getByRole('button', { name: 'Close assistant' })
      .click();
  }
  await page.getByText('Map position', { exact: true }).click();
  await page
    .getByRole('button', { name: 'Focus Thailand on map' })
    .getByText('estimated', { exact: true })
    .waitFor();
  if (await page.getByRole('heading', { name: 'Map assistant' }).count()) {
    throw new Error('The assistant opened before the Active Incidents workflow.');
  }
  for (const fixture of incidentFixtures) {
    const button = page
      .locator('.incident-list')
      .getByRole('button')
      .filter({ hasText: fixture.location });
    await button.click();
    await page.getByRole('button', { name: 'Find imagery', exact: true }).click();
    await page.getByRole('heading', { name: 'Ground view' }).waitFor();
    await page.getByRole('button', { name: 'Return to event' }).click();
    if (fixture !== incidentFixtures.at(-1)) {
      await page.getByRole('button', { name: 'Back to events' }).click();
    }
    await page.locator('.map-overlay').getByText(fixture.focusedCoordinate).waitFor();
  }
  await page
    .getByRole('button', { name: 'Ask about volcanic eruptions in Tanzania' })
    .click();
  if (
    (await page.getByRole('textbox', { name: 'Question' }).inputValue()) !==
    'What are the latest volcanic eruptions in Tanzania?'
  ) {
    throw new Error('The event handoff did not describe the supported country scope.');
  }
  await page
    .getByRole('complementary', { name: 'Disaster Monitor assistant' })
    .getByRole('button', { name: 'Close assistant' })
    .click();
  await page.getByRole('button', { name: 'Saved', exact: true }).click();
  await page.getByRole('heading', { name: 'Incident watches' }).waitFor();
  await page.getByLabel('Watch disaster').selectOption('wildfire');
  await page.getByLabel('Watch scope').selectOption('worldwide');
  const createWatch = page.getByRole('button', { name: 'Create watch' });
  await expect(
    createWatch,
    'Scheduled monitoring should become available',
  ).toBeEnabled();
  const createWatchResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/incident-watches') &&
      response.request().method() === 'POST',
  );
  await createWatch.click();
  if (!(await createWatchResponse).ok()) {
    throw new Error('The Incident Watch create request failed.');
  }
  const watchDeadline = Date.now() + 30_000;
  let scheduledAlertVisible = false;
  while (Date.now() < watchDeadline) {
    const response = await page.request.get(
      'http://127.0.0.1:8787/api/v1/incident-watches',
    );
    const watches = await response.json();
    if (
      watches.some(
        (watch) => watch.disaster === 'wildfire' && watch.unread_change_count === 1,
      )
    ) {
      scheduledAlertVisible = true;
      break;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  if (!scheduledAlertVisible) {
    throw new Error('The scheduled Incident Watch refresh did not emit an alert.');
  }
  await page.getByRole('button', { name: 'Refresh watches' }).click();
  const watchCard = page
    .locator('.incident-watch-card')
    .filter({ hasText: 'Worldwide' });
  await watchCard.getByText('Wildfire', { exact: true }).waitFor();
  await watchCard.getByText('1 unread', { exact: true }).waitFor();
  await watchCard.getByRole('button', { name: 'Show timeline for Worldwide' }).click();
  await page.getByText('New physical event discovered', { exact: true }).waitFor();
  await page
    .locator('.incident-watch-timeline')
    .getByRole('button', {
      name: 'Focus Equatorial wildfire perimeter fixture on map',
    })
    .click();
  const selectedWatchEvent = page.getByRole('complementary', {
    name: 'Wildfire',
    exact: true,
  });
  await selectedWatchEvent.getByRole('heading', { name: 'Wildfire' }).waitFor();
  await selectedWatchEvent.getByRole('button', { name: 'Find imagery' }).click();
  await page.getByRole('heading', { name: 'Ground view' }).waitFor();
  await page.getByRole('button', { name: 'Return to event' }).click();
  await page.getByRole('button', { name: 'Back to events' }).click();
  await page
    .locator('.map-overlay')
    .getByText(/-10\.00,\s*-55\.00/)
    .waitFor();
  await page.getByRole('button', { name: 'Saved', exact: true }).click();
  await watchCard.getByRole('button', { name: 'Show timeline for Worldwide' }).click();
  await page.getByRole('button', { name: 'Mark timeline read' }).click();
  await watchCard.getByText('0 unread', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Explore', exact: true }).click();
  await page.getByRole('button', { name: 'Ask a question' }).click();
  await page.getByRole('textbox', { name: 'Question' }).fill('Zoom into Japan.');
  await page.getByRole('button', { name: 'Sources', exact: true }).click();
  await expect(headerAction).toHaveAttribute('aria-expanded', 'false');
  await headerAction.click();
  const resumedQuestion = page.getByRole('textbox', { name: 'Question' });
  await expect(resumedQuestion).toBeFocused();
  await expect(resumedQuestion).toHaveValue('Zoom into Japan.');
  // Keep this request local and pending until the keyboard cancellation takes effect.
  const assistantEndpoint = '**/api/v1/assistant';
  const pending = [];
  const holdTurn = (route) => {
    pending.push(route);
  };
  await page.route(assistantEndpoint, holdTurn);
  try {
    await page.getByRole('button', { name: 'Ask assistant' }).click();
    await expect(page.getByRole('button', { name: 'Stop waiting' })).toBeVisible();
    await expect.poll(() => pending.length).toBe(1);
    await resumedQuestion.press('Tab');
    await expect(page.getByRole('button', { name: 'Stop waiting' })).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(resumedQuestion).toBeEditable();
    await expect(resumedQuestion).toBeFocused();
    await expect(resumedQuestion).toHaveValue('Zoom into Japan.');
    expect(pending).toHaveLength(1);
    await pending[0].abort();
  } finally {
    await page.unroute(assistantEndpoint, holdTurn);
  }
  const mapActionResponse = page.waitForResponse((response) =>
    response.url().endsWith('/api/v1/assistant'),
  );
  await page.getByRole('button', { name: 'Ask assistant' }).click();
  const mapAction = await mapActionResponse;
  if (!mapAction.ok()) {
    throw new Error('The agent map-tool request failed.');
  }
  const mapActionPayload = await mapAction.json();
  if (
    !Array.isArray(mapActionPayload.operator_actions) ||
    mapActionPayload.operator_actions.length !== 0
  ) {
    throw new Error('A request without an operator action produced a proposal.');
  }
  await page
    .locator('.message-assistant')
    .filter({ hasText: 'Showing Japan on the map.' })
    .waitFor();
  await page.getByText(/138\.00/).waitFor();
  await page
    .getByRole('textbox', { name: 'Question' })
    .fill(
      'Please give me the latest information about the earthquake in Japan on August 5, 2026.',
    );
  await page.getByRole('button', { name: 'Ask assistant' }).click();
  await page.getByText('Ishikawa, Japan', { exact: true }).waitFor({ timeout: 30_000 });
  await page.getByText(/37\.02,\s*137\.01/).waitFor();
  await page.getByRole('heading', { name: 'Situation summary' }).waitFor();
  await page.getByText('Buildings damaged: 4.').first().waitFor();
  await page.getByRole('link', { name: /Global situation fixture/ }).waitFor();
  await page.getByText('Investigation details').click();
  await page.getByText(/Selected the source-backed event/).waitFor();
  await assertNoHorizontalOverflow(
    page.locator('.message-list'),
    'The assistant transcript',
  );
  await assertNoHorizontalOverflow(
    page.locator('.message-assistant').last(),
    'The structured assistant response',
  );
  for (const sentinel of [
    'Venezuela',
    'VENEZUELA-FOREIGN-EVIDENCE-SENTINEL',
    'TOKYO-UNRELATED-EVIDENCE-SENTINEL',
    'GENERAL-MODEL-SENTINEL',
  ]) {
    if (await page.getByText(new RegExp(sentinel, 'i')).count()) {
      throw new Error(`Unexpected decoy content rendered: ${sentinel}`);
    }
  }
  await page
    .getByText(/Retrieved:/)
    .first()
    .waitFor();
  await page
    .getByRole('textbox', { name: 'Question' })
    .fill(
      'How many fatalities were reported for the August 5, 2026 earthquake in Japan?',
    );
  await page.getByRole('button', { name: 'Ask assistant' }).click();
  await page.getByRole('heading', { name: 'Focused answer' }).waitFor();
  await page
    .getByText(/Fatalities: 2/)
    .first()
    .waitFor();
  await page.getByRole('button', { name: 'New conversation' }).click();
  await page
    .getByRole('textbox', { name: 'Question' })
    .fill(
      'Show me the latest flood in Japan, show the last 24 hours, and monitor floods there every hour.',
    );
  const floodActionResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/assistant') &&
      response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: 'Ask assistant' }).click();
  if (!(await floodActionResponse).ok()) {
    throw new Error('The Operator Agent flood scenario failed.');
  }
  await page.getByText('Hokkaido flood fixture', { exact: true }).waitFor();
  await page.getByRole('heading', { name: 'Situation summary' }).waitFor();
  await page
    .getByText('This creates persistent bounded monitoring.', { exact: true })
    .waitFor();
  const watchesBeforeConfirmation = await page.request.get(
    'http://127.0.0.1:8787/api/v1/incident-watches',
  );
  if (!watchesBeforeConfirmation.ok()) {
    throw new Error('The pre-confirmation Incident Watch lookup failed.');
  }
  const watchesBefore = await watchesBeforeConfirmation.json();
  const matchingWatchesBefore = watchesBefore.filter(
    (watch) =>
      watch.disaster === 'flood' &&
      watch.scope.kind === 'country' &&
      watch.scope.country_code === 'JPN' &&
      watch.refresh_interval_seconds === 3600,
  );
  if (matchingWatchesBefore.length !== 0) {
    throw new Error('The Operator Agent created the flood watch before confirmation.');
  }
  await page
    .getByRole('complementary', { name: 'Disaster Monitor assistant' })
    .getByRole('button', { name: 'Close assistant' })
    .click();
  await page.getByRole('button', { name: 'Layers', exact: true }).click();
  if (!(await page.getByRole('radio', { name: '24h' }).isChecked())) {
    throw new Error('The Operator Agent did not apply the 24-hour display window.');
  }
  await page.getByRole('button', { name: 'Ask a question' }).click();
  const confirmWatchResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/incident-watches') &&
      response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: 'Confirm and create Incident Watch' }).click();
  if (!(await confirmWatchResponse).ok()) {
    throw new Error('The confirmed Operator Agent Incident Watch failed.');
  }
  await page.getByRole('heading', { name: 'Incident watches' }).waitFor();
  const watchesAfterConfirmationResponse = await page.request.get(
    'http://127.0.0.1:8787/api/v1/incident-watches',
  );
  const watchesAfterConfirmation = await watchesAfterConfirmationResponse.json();
  const matchingWatches = watchesAfterConfirmation.filter(
    (watch) =>
      watch.disaster === 'flood' &&
      watch.scope.kind === 'country' &&
      watch.scope.country_code === 'JPN' &&
      watch.refresh_interval_seconds === 3600,
  );
  if (matchingWatches.length !== 1) {
    throw new Error(
      'The Operator Agent did not create exactly one bounded flood watch.',
    );
  }
  await exerciseGroundImagery(page);
  const screenshotPath = process.env.SYSTEM_TEST_SCREENSHOT;
  if (screenshotPath) {
    await page.screenshot({ path: screenshotPath, fullPage: true });
  }
  const mobileScreenshotPath = process.env.SYSTEM_TEST_MOBILE_SCREENSHOT;
  if (mobileScreenshotPath) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: mobileScreenshotPath, fullPage: true });
  }
  if (browserErrors.length > 0) {
    throw new Error(`Browser errors detected:\n${browserErrors.join('\n')}`);
  }
  console.log(
    'System test passed: Active Incidents geometry, Incident Watch alert, Ground imagery coverage and opacity, assistant workflow, and Operator Agent v1 confirmation flow.',
  );
} finally {
  await browser?.close();
  await stopStack();
}
