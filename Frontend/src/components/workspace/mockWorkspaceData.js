export const MOCK_WORKSPACE_TASK = {
  title: 'Build a retryable task queue',
  category: 'JavaScript · Algorithms',
  difficulty: 'Intermediate',
  prompt:
    'Implement a small task queue that retries a failed task up to its configured limit before continuing to the next task.',
  instructions: [
    'Keep tasks in the order they were added.',
    'Retry a failed task up to the configured retry limit.',
    'Continue processing the queue after a task succeeds or exhausts its retries.',
  ],
};

export const MOCK_WORKSPACE_FILES = [
  {
    id: 'src/index.js',
    name: 'index.js',
    path: 'src/index.js',
    language: 'JavaScript',
    content: [
      "import { createQueue } from './queue.js';",
      '',
      'const queue = createQueue({ retries: 2 });',
      'queue.add(async () => {',
      "  console.log('Task started');",
      '});',
      '',
      'await queue.run();',
    ],
  },
  {
    id: 'src/queue.js',
    name: 'queue.js',
    path: 'src/queue.js',
    language: 'JavaScript',
    content: [
      'export function createQueue({ retries = 0 } = {}) {',
      '  const tasks = [];',
      '',
      '  return {',
      '    add(task) {',
      '      tasks.push(task);',
      '    },',
      '    async run() {',
      '      // TODO: implement the retryable task queue.',
      '    },',
      '  };',
      '}',
    ],
  },
  {
    id: 'tests/queue.test.js',
    name: 'queue.test.js',
    path: 'tests/queue.test.js',
    language: 'JavaScript',
    content: [
      "import { createQueue } from '../src/queue.js';",
      '',
      "describe('createQueue', () => {",
      "  it('retries a task before moving on', async () => {",
      '    // TODO: add tests for retry behavior.',
      '  });',
      '});',
    ],
  },
  {
    id: 'README.md',
    name: 'README.md',
    path: 'README.md',
    language: 'Markdown',
    content: [
      '# Retryable task queue',
      '',
      'Implement the queue described in the mock task instructions.',
      'Add tests for successful tasks and exhausted retries.',
    ],
  },
];
