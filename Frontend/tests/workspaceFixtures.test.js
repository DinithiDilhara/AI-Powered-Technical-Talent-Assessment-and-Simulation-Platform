import test from 'node:test';
import assert from 'node:assert/strict';
import { getMockWorkspaceFiles } from '../src/components/workspace/mockWorkspaceData.js';
import { createDemoService } from '../src/components/workspace/workspaceService.js';

const challengeTask = {
  title: 'Debug an async flow',
  instructions: ['Diagnose the race condition.'],
};

test('TF-1042/c2 loads React async-race starter and regression test files', () => {
  const files = getMockWorkspaceFiles('TF-1042', 'c2');
  const byPath = new Map(files.map((file) => [file.path, file.content]));

  assert.deepEqual([...byPath.keys()], [
    'src/AsyncSearch.jsx',
    'src/searchResults.js',
    'tests/asyncSearch.test.js',
    'README.md',
  ]);
  assert.match(byPath.get('src/AsyncSearch.jsx'), /useEffect/);
  assert.match(byPath.get('src/AsyncSearch.jsx'), /\.then\(setResults\)/);
  assert.match(byPath.get('src/searchResults.js'), /r: 160, react: 20/);
  assert.match(byPath.get('tests/asyncSearch.test.js'), /resolve after a newer request/);
  assert.doesNotMatch([...byPath.values()].join('\n'), /createQueue|retryable task queue/);
});

test('written-response, unknown, and mismatched assessment challenges get no mock starter files', async () => {
  for (const [assessmentId, challengeId] of [
    ['TF-1042', 'c1'],
    ['TF-1042', 'unknown'],
    ['TF-9999', 'c2'],
  ]) {
    const files = getMockWorkspaceFiles(assessmentId, challengeId);
    assert.deepEqual(files, []);
    const session = await createDemoService(challengeTask, files).open();
    assert.deepEqual(session.files, []);
  }
});

test('mock files are looked up using both assessment and challenge IDs', () => {
  assert.equal(getMockWorkspaceFiles('TF-1042', 'c2').length, 4);
  assert.deepEqual(getMockWorkspaceFiles('TF-1042', 'c3'), []);
  assert.deepEqual(getMockWorkspaceFiles('TF-1041', 'c2'), []);
});
