import { normalizeFiles, snapshotFiles } from './workspaceModel.js';

export function normalizeSession(response) {
  if (!response?.workspaceId || !response.task?.title || !Array.isArray(response.task.instructions)) {
    throw new Error('Invalid workspace response: expected workspaceId, task and files.');
  }
  return {workspaceId:String(response.workspaceId), task:{...response.task, prompt:response.task.prompt ?? response.task.description}, files:normalizeFiles(response.files)};
}
export function normalizeResult(response) {
  const statuses=['completed','failed','timeout','compilation_error','runtime_error','rejected','unavailable','cancelled'];
  const normalizedTests=response?.test_results ?? response?.tests;
  if (!response || !statuses.includes(response.status) || !Array.isArray(normalizedTests)) {
    throw new Error('Invalid execution response. Confirm the execution API contract.');
  }
  return {status:response.status, simulated:false, stdout:String(response.stdout ?? ''), stderr:String(response.stderr ?? ''), exitCode:response.exitCode ?? response.exit_code ?? null, durationMs:response.durationMs ?? response.duration_ms ?? null,
    testSummary:response.test_summary ?? null,
    deterministicScore:response.deterministic_score ?? null,
    runId:response.run_id ?? null,
    tests:normalizedTests.map((test, index) => ({
      id:String(test.test_case_id ?? test.id ?? index),
      name:test.test_name != null ? String(test.test_name) : (test.name != null ? String(test.name) : 'Hidden test'),
      status:['passed','failed','skipped','timeout','error'].includes(test.status) ? test.status : 'unknown',
      message:String(test.error_message ?? test.message ?? ''),
      actualOutput:test.actual_output ?? null,
      expectedOutput:test.expected_output ?? null,
    }))};
}
export function createDemoService(task, files = []) {
  return {
    mode:'demo',
    async open() { return normalizeSession({workspaceId:'demo-workspace', task, files}); },
    async run() {
      // A fixed fixture exercises the UI only. Never evaluate candidate source.
      return {status:'simulated', simulated:true, stdout:'[Example output — not executed] Placeholder output only.', stderr:'[Example diagnostics — not executed] No program was run.', exitCode:null, durationMs:null, tests:[
        {id:'example-1', name:'Example check (not evaluated)', status:'skipped', message:'Not evaluated; illustrative placeholder only. No code was executed.'},
      ]};
    },
    async submit() { return {simulated:true, message:'Submission acknowledged locally. Nothing was sent or recorded by the backend.'}; },
  };
}
const pendingStatuses = new Set(['queued', 'running', 'cancelling']);

function pause(milliseconds, signal) {
  return new Promise((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      reject(new DOMException('Request interrupted; the server run may still be active.', 'AbortError'));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', abort);
      resolve();
    }, milliseconds);
    if (signal?.aborted) abort();
    else signal?.addEventListener('abort', abort, {once:true});
  });
}

// Existing apiRequest is injected to keep this module independently testable.
// Keep this instance while the workspace is mounted: its frozen request survives
// a lost HTTP response and can be resumed without creating another execution.
export function createHttpWorkspaceService({request, token, assessmentId, taskId, onRunChange = () => {}, pollIntervalMs = 750}) {
  if (!token) throw new Error('Sign in as a candidate to use live workspace APIs.');
  const post = (path, body, signal) => request(path, {method:'POST', token, body, signal});
  const pathFor = (id, action) => `/workspaces/${encodeURIComponent(id)}/${action}`;
  let active = null;
  function setActive(value) {
    active = value;
    onRunChange(value ? {runId:value.requestId, workspaceId:value.workspaceId, action:value.action} : null);
  }
  async function postSnapshot(operation, signal) {
    try {
      return await post(pathFor(operation.workspaceId, `${operation.action}?wait=false`), {
        requestId:operation.requestId, files:operation.files,
      }, signal);
    } catch (error) {
      // Validation/admission can reject a request before a durable run exists.
      // A POST error alone cannot prove that: the backend may already hold a
      // receipt even when its controller rejects or conflicts with the request.
      if ([400,401,403,404,409,413,415,422].includes(error.status) && !signal?.aborted) {
        try {
          await request(pathFor(operation.workspaceId, `runs/${operation.requestId}`), {method:'GET', token, signal});
        } catch (probeError) {
          if (probeError.status === 404 && !signal?.aborted && active === operation) setActive(null);
        }
      }
      throw error;
    }
  }
  async function complete(operation, response, signal) {
    const pollDeadline = Date.now() + 365_000;
    while (pendingStatuses.has(response?.status)) {
      if (response.run_id !== operation.requestId) throw new Error('Execution response did not match this run.');
      if (Date.now() >= pollDeadline) throw new Error('Execution is still pending. Resume this run to retrieve its result.');
      await pause(pollIntervalMs, signal);
      response = await request(pathFor(operation.workspaceId, `runs/${operation.requestId}`), {method:'GET', token, signal});
    }
    if (response?.run_id && response.run_id !== operation.requestId) throw new Error('Execution response did not match this run.');
    return normalizeResult(response);
  }
  async function dispatch(operation, signal, resume = false) {
    let result;
    if (resume) {
      try {
        result = await request(pathFor(operation.workspaceId, `runs/${operation.requestId}`), {method:'GET', token, signal});
      } catch (error) {
        if (error.status !== 404) throw error;
      }
    }
    let submissionId = operation.submissionId;
    if (!result) {
      const response = await postSnapshot(operation, signal);
      if (operation.action === 'submit') {
        submissionId = response?.submissionId ?? response?.submission_id;
        if (!submissionId || response.status !== 'task_submitted' || !response.run) throw new Error('Task evaluation was not confirmed by the server.');
        operation.submissionId = submissionId;
        result = response.run;
      } else result = response;
    }
    const run = await complete(operation, result, signal);
    if (operation.action === 'submit' && !submissionId) {
      // The initial response may have been lost. Replaying the same immutable
      // request retrieves its task receipt rather than submitting a second run.
      const receipt = await postSnapshot(operation, signal);
      submissionId = receipt?.submissionId ?? receipt?.submission_id;
      if (!submissionId || receipt.status !== 'task_submitted') throw new Error('Task evaluation was not confirmed by the server.');
    }
    setActive(null);
    if (operation.action !== 'submit') return run;
    const evaluationRecorded = !['unavailable','rejected','cancelled'].includes(run.status);
    const message = evaluationRecorded
      ? `Task evaluation recorded for submission ${submissionId}. Submit the assessment separately when all tasks are ready.`
      : `Task submission acknowledged for submission ${submissionId}. Grading ${run.status}; no final grade was recorded.`;
    return {simulated:false, submissionId, run, evaluationRecorded, message};
  }
  function start(action, {workspaceId, files}, signal) {
    const frozenFiles = snapshotFiles(files);
    if (active) throw new Error('Resume or cancel the pending execution before starting another run.');
    if (!globalThis.crypto?.randomUUID) throw new Error('A secure browser context is required to create execution request IDs.');
    const operation = {action, workspaceId, files:frozenFiles, requestId:globalThis.crypto.randomUUID()};
    setActive(operation);
    return dispatch(operation, signal);
  }
  return {
    mode:'api',
    async open(signal) { return normalizeSession(await post('/workspaces', {assessmentId, taskId:taskId || null}, signal)); },
    async run(input, signal) { return start('run', input, signal); },
    async submit(input, signal) { return start('submit', input, signal); },
    async resume(signal) {
      if (!active) throw new Error('There is no pending execution to resume.');
      return dispatch(active, signal, true);
    },
    async cancel(signal) {
      if (!active) throw new Error('There is no pending execution to cancel.');
      if (active.action === 'submit') throw new Error('Accepted task grading continues until it finishes. Resume this run to retrieve its result.');
      const response = await request(pathFor(active.workspaceId, `runs/${active.requestId}`), {method:'DELETE', token, signal});
      if (!['cancelling','cancelled','completed'].includes(response?.status)) throw new Error('The server did not confirm execution cancellation.');
      // Cancellation is a request. Keep the ID until GET observes a final result.
      return response;
    },
  };
}
