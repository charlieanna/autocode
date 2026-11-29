const assert = require('node:assert/strict');
const { test } = require('node:test');
const { vscodeExecutable } = require('./host/vscode-executable.cjs');

test('an explicitly installed editor requires no network', async () => {
  assert.equal(await vscodeExecutable({ installed: '/editor', download: assert.fail }), '/editor');
});

test('a transient setup failure retries the same pinned editor', async () => {
  const attempts = [];
  const executable = await vscodeExecutable({ installed: '', download(options) {
    attempts.push(options);
    if (attempts.length === 1) throw new Error('version lookup failed');
    return '/editor';
  } });
  assert.deepEqual(attempts, [attempts[0], attempts[0]]);
  assert.match(attempts[0].version, /^\d+\.\d+\.\d+$/);
  assert.equal(executable, '/editor');
});

test('persistent setup failure surfaces the last error after two attempts', async () => {
  let calls = 0;
  await assert.rejects(vscodeExecutable({ installed: '', download() {
    throw new Error(`setup failure ${++calls}`);
  } }), /setup failure 2/);
  assert.equal(calls, 2);
});
