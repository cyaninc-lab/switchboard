import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { DAEMON_PORT, DATA } from '../playwright.config';
const daemon = process.env.SB_DAEMON ?? '../.venv/bin/switchboard-daemon';

test('Up in an empty box brings back your last message', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '+ Connect a machine' }).click();
  await page.getByLabel('Daemon address').fill(`http://127.0.0.1:${DAEMON_PORT}`);
  await page.getByLabel('One-time code').fill(execFileSync(daemon, ['--data', DATA, 'pair']).toString().trim());
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByRole('button', { name: '+ Add' }).click();
  const dialog = page.getByRole('form', { name: 'Add to Switchboard' });
  await dialog.getByRole('tab', { name: 'New session' }).click();
  await dialog.getByLabel(/Folder on/).fill('/tmp');
  await dialog.getByLabel('Name in the tree').fill('Keys');
  await dialog.getByRole('button', { name: 'Create session' }).click();

  const box = page.getByLabel('Message this session');
  await box.fill('say it again please');
  await box.press('Enter');
  await expect(page.getByRole('log').getByText('say it again please')).toBeVisible();
  await expect(box).toHaveValue('');
  await box.press('ArrowUp');
  await expect(box).toHaveValue('say it again please');
  await box.fill('');
  await box.fill('and a second one'); await box.press('Enter');
  await expect(page.getByRole('log').getByText('and a second one').first()).toBeVisible();
  await expect(box).toHaveValue('');
  await box.press('ArrowUp'); await expect(box).toHaveValue('and a second one');
  await box.press('ArrowUp'); await expect(box).toHaveValue('say it again please');  // further back
  await box.press('ArrowUp'); await expect(box).toHaveValue('say it again please');  // the oldest: stays
  await box.press('ArrowDown'); await expect(box).toHaveValue('and a second one');
  await box.press('ArrowDown'); await expect(box).toHaveValue('');  // back to an empty box
  await box.fill('typed'); await box.press('ArrowUp'); await expect(box).toHaveValue('typed');  // your own text isn't replaced
});

test("the footer shows the plan's use after a reply", async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '+ Connect a machine' }).click();
  await page.getByLabel('Daemon address').fill(`http://127.0.0.1:${DAEMON_PORT}`);
  await page.getByLabel('One-time code').fill(execFileSync(daemon, ['--data', DATA, 'pair']).toString().trim());
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByRole('button', { name: '+ Add' }).click();
  const dialog = page.getByRole('form', { name: 'Add to Switchboard' });
  await dialog.getByRole('tab', { name: 'New session' }).click();
  await dialog.getByLabel(/Folder on/).fill('/tmp');
  await dialog.getByLabel('Name in the tree').fill('Plan');
  await dialog.getByRole('button', { name: 'Create session' }).click();
  const box = page.getByLabel('Message this session');
  await box.fill('hello');
  await box.press('Enter');
  await expect(page.getByRole('contentinfo')).toContainText('5h 34% · week 12%');
});

test("a command's arguments: its hint shows, Tab picks a choice", async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '+ Connect a machine' }).click();
  await page.getByLabel('Daemon address').fill(`http://127.0.0.1:${DAEMON_PORT}`);
  await page.getByLabel('One-time code').fill(execFileSync(daemon, ['--data', DATA, 'pair']).toString().trim());
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByRole('button', { name: '+ Add' }).click();
  const dialog = page.getByRole('form', { name: 'Add to Switchboard' });
  await dialog.getByRole('tab', { name: 'New session' }).click();
  await dialog.getByLabel(/Folder on/).fill('/tmp');
  await dialog.getByLabel('Name in the tree').fill('Args');
  await dialog.getByRole('button', { name: 'Create session' }).click();
  const box = page.getByLabel('Message this session');
  await box.fill('/code-rev');
  await box.press('Tab');
  await expect(box).toHaveValue('/code-review ');
  const args = page.getByRole('listbox', { name: 'Arguments for /code-review' });
  await expect(args).toContainText('/code-review [low|medium|high|max] [--fix]');
  await box.press('ArrowDown');
  await box.press('Tab');
  await expect(box).toHaveValue('/code-review medium ');
  await box.pressSequentially('h');  // the next argument has no choices: just the hint
  await expect(args.getByRole('option')).toHaveCount(0);
});

test('!command runs on the machine and shows as a Bash window, without a turn', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '+ Connect a machine' }).click();
  await page.getByLabel('Daemon address').fill(`http://127.0.0.1:${DAEMON_PORT}`);
  await page.getByLabel('One-time code').fill(execFileSync(daemon, ['--data', DATA, 'pair']).toString().trim());
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByRole('button', { name: '+ Add' }).click();
  const dialog = page.getByRole('form', { name: 'Add to Switchboard' });
  await dialog.getByRole('tab', { name: 'New session' }).click();
  await dialog.getByLabel(/Folder on/).fill('/tmp');
  await dialog.getByLabel('Name in the tree').fill('Bang');
  await dialog.getByRole('button', { name: 'Create session' }).click();
  await expect(page.getByRole('tablist', { name: 'Open sessions' }).getByRole('tab', { name: 'Bang' })).toHaveAttribute('aria-selected', 'true');
  const box = page.getByLabel('Message this session'), log = page.getByRole('log', { name: 'Session history' });
  await box.fill('!echo hi-from-bang && pwd');
  await expect(page.locator('.prompt.bangp')).toHaveText('!');  // the prompt says it's a command
  await box.press('Enter');
  const win = log.locator('.result', { hasText: 'hi-from-bang' });
  await expect(win.locator('.cmdline')).toContainText('echo hi-from-bang && pwd');
  await expect(win).toContainText('/tmp');  // ran in the session's folder
  await expect(log).not.toContainText('Done:');  // no turn
  await expect(box).toHaveValue('');
});

test('compacting shows while it runs; the summary folds away; idle compaction is a setting', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '+ Connect a machine' }).click();
  await page.getByLabel('Daemon address').fill(`http://127.0.0.1:${DAEMON_PORT}`);
  await page.getByLabel('One-time code').fill(execFileSync(daemon, ['--data', DATA, 'pair']).toString().trim());
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByRole('button', { name: '+ Add' }).click();
  const dialog = page.getByRole('form', { name: 'Add to Switchboard' });
  await dialog.getByRole('tab', { name: 'New session' }).click();
  await dialog.getByLabel(/Folder on/).fill('/tmp');
  await dialog.getByLabel('Name in the tree').fill('Compact me');
  await dialog.getByRole('button', { name: 'Create session' }).click();
  await expect(page.getByRole('tablist', { name: 'Open sessions' }).getByRole('tab', { name: 'Compact me' })).toHaveAttribute('aria-selected', 'true');
  const box = page.getByLabel('Message this session'), log = page.getByRole('log', { name: 'Session history' });
  await box.fill('/compact'); await box.press('Enter');
  await expect(page.getByRole('status', { name: 'Compacting' })).toContainText('Compacting the conversation');
  await page.screenshot({ path: 'e2e/.results/compacting.png' });
  await expect(page.getByRole('status', { name: 'Compacting' })).toHaveCount(0);
  await expect(log).toContainText('Conversation compacted: 412k → 18k tokens');
  const summary = log.locator('details.summary');
  await expect(summary).toContainText('Compacted here: Claude carries on from this summary of the conversation above');
  await expect(summary.locator('.md')).toBeHidden();  // folded
  // read back from the transcript, the /compact and its "Compacted" aren't shown as messages from you
  await page.reload();
  await page.getByRole('navigation', { name: 'Sessions' }).getByRole('button', { name: /Compact me/ }).click();
  await expect(log.locator('details.summary')).toContainText('Compacted here: Claude carries on from this summary of the conversation above');
  await expect(log).not.toContainText('❯/compact');
  await expect(log).not.toContainText('❯Compacted');
  // the machine's setting, and a session can be kept out from its right-click menu
  await page.getByRole('navigation', { name: 'Sessions' }).getByRole('button', { name: /Compact me/ }).click({ button: 'right' });
  await page.getByRole('menuitem', { name: "Don't auto-compact this session" }).click();
  await page.getByRole('navigation', { name: 'Sessions' }).getByRole('button', { name: /Compact me/ }).click({ button: 'right' });
  await expect(page.getByRole('menuitem', { name: 'Auto-compact this session' })).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Settings' }).click();
  await page.getByRole('dialog', { name: 'Settings' }).getByRole('tab', { name: 'Sessions' }).click();
  await expect(page.getByRole('combobox', { name: 'Compact idle sessions' })).toHaveValue('150000');  // on by default
  await expect(page.getByRole('combobox', { name: 'Compact sessions at' })).toHaveValue('300000');
});
