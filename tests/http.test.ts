import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { once } from 'node:events';
import { get } from 'node:http';

test('HTTP 本地免密访问、来源限制、创建和续办', { timeout: 15000 }, async () => {
  const directory = mkdtempSync(join(tmpdir(), 'sac-http-'));
  const child = spawn(process.execPath, [resolve('dist/server.js')], {
    env: { ...process.env, SAC_MODE: 'demo', SAC_PORT: '14319', SAC_DATA_DIR: directory }, stdio: ['pipe', 'pipe', 'pipe'],
  });
  const exited = once(child, 'exit');
  try {
    const [chunk] = await once(child.stdout, 'data');
    const base = 'http://127.0.0.1:14319';
    assert.ok(String(chunk).includes(base + '/'));
    assert.ok(!String(chunk).includes('#'));
    const headers = { 'Content-Type': 'application/json' };
    assert.equal((await fetch(base + '/api/state')).status, 200);
    assert.equal((await fetch(base + '/api/state', { headers: { ...headers, Origin: 'https://example.org' } })).status, 403);
    // Node fetch replaces Host; use the HTTP client to test the actual header boundary.
    const foreignHostStatus = await new Promise<number | undefined>((resolve, reject) => {
      get(base + '/api/state', { headers: { Host: 'other.local' } }, response => {
        response.resume(); resolve(response.statusCode);
      }).on('error', reject);
    });
    assert.equal(foreignHostStatus, 403);
    const input = { issue: 'T-1', title: '测试 BUG', instruction: '请排查', eventId: 'C-1' };
    for (let i = 0; i < 2; i++) assert.equal((await fetch(base + '/api/demo', { method: 'POST', headers, body: JSON.stringify(input) })).status, 200);
    async function waitFor(status: string) {
      for (let i = 0; i < 30; i++) {
        const state = await (await fetch(base + '/api/state', { headers })).json();
        if (state.tasks[0]?.status === status) return state.tasks;
        await new Promise(resolve => setTimeout(resolve, 100));
      }
      throw new Error(`未达到状态 ${status}`);
    }
    const tasks = await waitFor('waiting');
    assert.equal(tasks.length, 1);
    assert.equal((await fetch(`${base}/api/tasks/${tasks[0].id}/reply`, { method: 'POST', headers, body: JSON.stringify({ text: '复现材料' }) })).status, 200);
    const completed = (await waitFor('completed'))[0];
    assert.equal(completed.threadId, tasks[0].threadId);
    assert.equal(completed.messages.length, 4);
  } finally {
    child.kill(); await exited;
    rmSync(directory, { recursive: true, force: true });
  }
});
