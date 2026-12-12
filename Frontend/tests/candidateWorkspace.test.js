import test from 'node:test';
import assert from 'node:assert/strict';
import {
  candidateAssessmentPath,
  candidateWorkspacePath,
  findWorkspaceChallenge,
  isCodingChallenge,
  taskForChallenge,
} from '../src/components/workspace/candidateWorkspace.js';
import {candidateRouteRedirect} from '../src/authFlow.js';
import {createDemoService} from '../src/components/workspace/workspaceService.js';

const assessment = {
  id: 'assessment/42',
  role: 'Backend Engineering',
  instructions: 'Use clear names.\nExplain tradeoffs.',
  challenges: [
    {id: 'written-9', type: 'Written response', title: 'API design', prompt: 'Describe a safe API.'},
    {id: 'code-27', type: 'Coding challenge', title: 'Queue implementation', prompt: 'Implement a retryable queue.'},
  ],
};

test('normal candidate flow opens the selected coding challenge using dynamic IDs', () => {
  const challenge = assessment.challenges[1];
  assert.equal(isCodingChallenge(challenge), true);
  assert.equal(
    candidateAssessmentPath(assessment.id, null),
    '/candidate/assessment/assessment%2F42',
  );
  assert.equal(
    candidateWorkspacePath(assessment.id, challenge),
    '/candidate/assessment/assessment%2F42/workspace?challengeId=code-27',
  );
  assert.equal(
    candidateWorkspacePath(assessment.id, challenge, {preview: true}),
    '/candidate/assessment/assessment%2F42/workspace?challengeId=code-27&preview=1',
  );
});

test('written-response challenges remain on the existing assessment page', () => {
  const challenge = assessment.challenges[0];
  assert.equal(isCodingChallenge(challenge), false);
  assert.equal(candidateWorkspacePath(assessment.id, challenge), null);
});

test('workspace selection honors the requested challenge and defaults to the first coding challenge', () => {
  assert.equal(findWorkspaceChallenge(assessment, 'code-27'), assessment.challenges[1]);
  assert.equal(findWorkspaceChallenge(assessment, 'written-9'), null);
  assert.equal(findWorkspaceChallenge(assessment, 'unknown'), null);
  assert.equal(findWorkspaceChallenge(assessment), assessment.challenges[1]);
});

test('workspace back navigation returns to the selected challenge and retains preview state', () => {
  assert.equal(
    candidateAssessmentPath(assessment.id, assessment.challenges[1], {preview: true}),
    '/candidate/assessment/assessment%2F42?challengeId=code-27&preview=1',
  );
  assert.equal(candidateRouteRedirect({role: 'candidate'}, []) , null);
  assert.equal(candidateRouteRedirect(null), '/login');
});

test('workspace instructions are built from the selected challenge rather than sample task data', () => {
  const task = taskForChallenge(assessment.challenges[1], assessment);
  assert.equal(task.title, 'Queue implementation');
  assert.equal(task.prompt, 'Implement a retryable queue.');
  assert.equal(task.category, 'Backend Engineering · Coding challenge');
  assert.deepEqual(task.instructions, ['Use clear names.', 'Explain tradeoffs.']);
});

test('demo workspace opens with the selected challenge task details', async () => {
  const task = taskForChallenge(assessment.challenges[1], assessment);
  const session = await createDemoService(task).open();
  assert.deepEqual(session.task, task);
});

test('nested task details override challenge presentation fields when supplied', () => {
  const challenge = {
    id: 'nested-3',
    type: 'Technical challenge',
    title: 'Outer title',
    prompt: 'Outer prompt',
    task: {title: 'Task title', description: 'Task description', instructions: ['Task-specific rule']},
  };
  assert.deepEqual(taskForChallenge(challenge, assessment), {
    title: 'Task title',
    category: 'Backend Engineering · Technical challenge',
    difficulty: 'Not specified',
    prompt: 'Task description',
    instructions: ['Task-specific rule'],
  });
});
