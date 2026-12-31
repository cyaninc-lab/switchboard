import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { DAEMON_PORT, DATA } from '../playwright.config';

const daemon = process.env.SB_DAEMON ?? '../.venv/bin/switchboard-daemon';

test('watches: notify and wake-an-agent both land in the inbox', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '+ Connect a machine' }).click();
  await page.getByLabel('Daemon address').fill(`http://127.0.0.1:${DAEMON_PORT}`);
  await page.getByLabel('One-time code').fill(execFileSync(daemon, ['--data', DATA, 'pair']).toString().trim());
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  await page.getByRole('button', { name: '+ Add' }).click();
  const add = page.getByRole('form', { name: 'Add to Switchboard' });
  await add.getByRole('button', { name: /Deploy #52 rolled back/ }).click();
  await add.getByRole('button', { name: 'Add to tree' }).click();
  const inbox = page.getByRole('complementary', { name: 'Inbox' });

  // a command watch that just notifies
  await page.getByRole('button', { name: 'Watches' }).click();
  const dlg = page.getByRole('dialog', { name: 'Watches' });
  await dlg.getByRole('button', { name: 'New watch' }).click();
  const form = dlg.getByRole('form', { name: 'Edit watch' });
  await form.getByRole('button', { name: 'Save watch' }).click();
  await expect(form.getByText('Give it a name')).toBeVisible();
  await form.getByLabel('Name').fill('Disk check');
  await form.getByRole('radio', { name: 'Command' }).click();
  await form.getByLabel('Command').fill(`python3 -c "print('disk ok')"`);
  await form.getByRole('button', { name: 'Save watch' }).click();
  await expect(dlg.getByRole('list', { name: /Watches on/ })).toContainText('Disk check');
  await dlg.getByRole('listitem').filter({ hasText: 'Disk check' }).getByRole('button', { name: 'Test' }).click();  // its own row: other specs share the daemon
  await expect(inbox.getByRole('article', { name: /Disk check/ })).toContainText('disk ok');

  // a schedule that wakes an agent: its reply comes back to the inbox
  await dlg.getByRole('button', { name: 'New watch' }).click();
  await form.getByLabel('Name').fill('Morning check');
  await form.getByLabel('…or daily at').fill('08:00');
  await form.getByRole('radio', { name: 'Wake an agent' }).click();
  await form.getByLabel('Session to wake').selectOption({ label: 'Deploy #52 rolled back' });
  await form.getByLabel('Permission mode while woken').selectOption('auto');
  await form.getByLabel('Instructions for the agent').fill('Summarise anything new.');
  await page.screenshot({ path: 'e2e/.results/watch-form.png' });
  await form.getByRole('button', { name: 'Save watch' }).click();
  const row = dlg.getByRole('listitem').filter({ hasText: 'Morning check' });
  await expect(row).toContainText('wakes Deploy #52 rolled back');
  await expect(row).toContainText('daily at 08:00');
  await row.getByRole('button', { name: 'Test' }).click();
  const reply = inbox.getByRole('article', { name: /Morning check: agent replied/ });
  await expect(reply).toContainText('Summarise anything new.', { timeout: 10000 });  // the fake agent echoes its prompt
  await page.screenshot({ path: 'e2e/.results/inbox.png' });

  // unread count, open the session from the inbox, mark all read
  await expect(page.getByRole('button', { name: /Inbox \(\d+ unread\)/ })).toBeVisible();
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  await reply.getByRole('button', { name: 'Open session' }).click();
  await expect(page.getByText('/srv/agents/shorts-app')).toBeVisible();
  // the watch's prompt shows in the chat as the watch's own folded card, not as something you typed
  const card = page.getByRole('group', { name: 'Watch Morning check' }).last();
  await expect(card.locator('summary')).toContainText('Morning check ·');
  await expect(card.locator('.watchbody')).toBeHidden();
  await card.locator('summary').click();
  await expect(card.locator('.watchbody')).toContainText('Summarise anything new.');
  await expect(page.locator('.you').filter({ hasText: 'Switchboard watch' })).toHaveCount(0);
  await page.screenshot({ path: 'e2e/.results/watch-card.png' });
  // a quiet watch whose agent had nothing new: that whole turn stays out of the chat
  const { url: mu, token } = JSON.parse(await page.evaluate(() => localStorage.getItem('switchboard.machines')!))[0];
  const h = { Authorization: `Bearer ${token}` };
  const eid = (await (await page.request.get(`${mu}/v1/entries`, { headers: h })).json()).entries.find((e: any) => e.name === 'Deploy #52 rolled back').id;
  const qw = await (await page.request.post(`${mu}/v1/watches`, { headers: h, data: { name: 'Quiet check', kind: 'schedule', action: 'wake',
    entry_id: eid, config: { every_minutes: 600, quiet: true }, instructions: 'Say if anything changed on this quiet day.' } })).json();
  await page.request.post(`${mu}/v1/watches/${qw.id}/test`, { headers: h });
  // the turn happened (the daemon has it) ...
  await expect.poll(async () => JSON.stringify(await (await page.request.get(`${mu}/v1/entries/${eid}/messages`, { headers: h })).json()), { timeout: 10000 })
    .toContain('NOTHING_NEW');
  await page.waitForTimeout(500);
  // ... and the chat doesn't show it
  await expect(page.getByRole('group', { name: 'Watch Quiet check' })).toHaveCount(0);
  await expect(page.getByRole('log', { name: 'Session history' })).not.toContainText('NOTHING_NEW');
  await page.request.delete(`${mu}/v1/watches/${qw.id}`, { headers: h });
  await inbox.getByRole('button', { name: 'Mark all read' }).click();
  await expect(page.getByRole('button', { name: 'Inbox (0 unread)' })).toBeVisible();

  // delete an item (gone from every device)
  const disk = inbox.getByRole('article', { name: /Disk check/ }).first();
  const before = await inbox.getByRole('article').count();
  await disk.getByRole('button', { name: 'Delete' }).click();
  await expect(inbox.getByRole('article')).toHaveCount(before - 1);

  // a push watch: its address and secret show once; a local program's event lands in the inbox
  await page.getByRole('button', { name: 'Watches' }).click();
  await dlg.getByRole('button', { name: 'New watch' }).click();
  await form.getByLabel('Name').fill('Chat relay');
  await form.getByRole('radio', { name: 'Push' }).click();
  await form.getByLabel('Gather events for (seconds)').fill('0');
  await form.getByRole('button', { name: 'Save watch' }).click();
  const shown = dlg.getByRole('status', { name: 'Push address' });
  const url = (await shown.locator('p.mono').first().textContent())!.match(/POST (\S+)/)![1];
  const secret = (await shown.getByLabel('Secret').textContent())!.trim();
  expect(url).toContain(`127.0.0.1:${DAEMON_PORT}/v1/watches/`);
  await page.screenshot({ path: 'e2e/.results/push-watch.png' });
  expect((await fetch(url, { method: 'POST', body: 'Steve: are we on for 3pm?', headers: { Authorization: 'Bearer wrong' } })).status).toBe(401);
  expect((await fetch(url, { method: 'POST', body: 'Steve: are we on for 3pm?', headers: { Authorization: `Bearer ${secret}` } })).status).toBe(202);
  await expect(inbox.getByRole('article', { name: /Chat relay/ })).toContainText('are we on for 3pm', { timeout: 10000 });
  await shown.getByRole('button', { name: 'Done' }).click();
  await expect(dlg.getByRole('listitem').filter({ hasText: 'Chat relay' })).toContainText('push · gathers 0 s');

  // tidy up (the specs share one demo daemon)
  for (const name of ['Disk check', 'Morning check', 'Chat relay']) await dlg.getByRole('button', { name: `Delete ${name}` }).click();
  await expect(dlg.getByText('No watches on demo yet.')).toBeVisible();
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  // delete all: asks once more, then empties it
  await inbox.getByRole('button', { name: 'Delete all' }).click();
  await expect(inbox.getByRole('article', { name: /Chat relay/ })).toBeVisible();
  await page.screenshot({ path: 'e2e/.results/inbox-delete-all.png' });
  await inbox.getByRole('button', { name: /^Delete all \d+\?$/ }).click();
  await expect(inbox.getByRole('article')).toHaveCount(0);
  await expect(inbox.getByRole('button', { name: /Delete all/ })).toHaveCount(0);
  await page.locator('nav .entry.sel').click({ button: 'right' }); await page.getByRole('menuitem', { name: 'Remove from tree' }).click();
});
