import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Store } from '../src/store.js';
import { DemoEngine } from '../src/codex.js';
import { command, issueRows, rows } from '../src/coding.js';

test('评论去重、待答状态重启恢复和同一会话续办', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'sac-test-'));
  try {
    const store = new Store(dir);
    const task = store.ingest('demo', '123', 'BUG', '请排查', 'comment-1')!;
    assert.equal(store.ingest('demo', '123', 'BUG', '编辑后', 'comment-1'), undefined);
    const engine = new DemoEngine();
    const first = await engine.run(task);
    assert.equal(first.kind, 'question');
    task.status = 'waiting'; store.message(task, 'assistant', first.text); store.save();
    const recovered = new Store(dir);
    recovered.reply(task.id, '先读档，再切换章节');
    assert.throws(() => recovered.reply(task.id, '重复点击'));
    const continued = recovered.state.tasks[0];
    assert.equal(continued.threadId, task.threadId);
    assert.equal((await engine.run(continued)).kind, 'result');
    assert.equal(continued.messages.filter(m => m.role === 'assistant').length, 1);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
test('执行中断后不自动重发，显示待核对', () => {
  const dir = mkdtempSync(join(tmpdir(), 'sac-test-'));
  try {
    const store = new Store(dir);
    store.ingest('demo', '1', 'BUG', '请排查', '1')!.status = 'running'; store.save();
    assert.equal(new Store(dir).state.tasks[0].status, 'uncertain');
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
test('独立口令和严格响应匹配', () => {
  assert.equal(command('@SA 请排查'), '请排查');
  assert.equal(command('@SA'), undefined);
  assert.equal(command('@SAC 请排查'), undefined);
  assert.equal(command('@SAC'), undefined);
  assert.equal(command('别人说 @SA 请排查'), undefined);
  assert.equal(command('@SAfoo 请排查'), undefined);
  assert.deepEqual(issueRows({ Data: { List: [{ Code: 123, IssueStatusId: 1 }], TotalPage: 1 } }), [{ Code: 123, IssueStatusId: 1 }]);
  assert.deepEqual(rows({ Response: { Data: [{ IssueCode: 123 }] } }, 'IssueCode'), [{ IssueCode: 123 }]);
  assert.throws(() => rows({ unexpected: 'bad' }, 'IssueCode'));
});
