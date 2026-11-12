import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { once } from 'node:events';

test('HTTP 鉴权、创建、重复投递、回答和续办', { timeout: 15000 }, async () => {
  const directory = mkdtempSync(join(tmpdir(), 'sac-http-'));
  const child = spawn(process.execPath, [resolve('dist/server.js')], {
    env: { ...process.env, SAC_MODE: 'demo', SAC_PORT: '14319', SAC_DATA_DIR: directory }, stdio: ['pipe', 'pipe', 'pipe'],
  });
  const exited = once(child, 'exit');
  try {
    const [chunk] = await once(child.stdout, 'data');
    const token = String(chunk).match(/#([a-f0-9]{64})/)?.[1];
    assert.ok(token);
    const base = 'http://127.0.0.1:14319';
    const headers = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' };
    assert.equal((await fetch(base + '/api/state')).status, 403);
    assert.equal((await fetch(base + '/api/state', { headers: { ...headers, Origin: 'https://example.org' } })).status, 403);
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
