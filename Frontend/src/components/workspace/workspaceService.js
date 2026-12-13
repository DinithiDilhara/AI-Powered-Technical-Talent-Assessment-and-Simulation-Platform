import { normalizeFiles, snapshotFiles } from './workspaceModel.js';

export function normalizeSession(response) {
  if (!response?.workspaceId || !response.task?.title || !Array.isArray(response.task.instructions)) {
    throw new Error('Invalid workspace response: expected workspaceId, task and files.');
  }
  return {workspaceId:String(response.workspaceId), task:response.task, files:normalizeFiles(response.files)};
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
// Proposed contract only. Enable explicitly after Members 1, 3 and 4 agree.
// Existing apiRequest is injected to keep this module independently testable.
export function createHttpWorkspaceService({request, token, assessmentId, taskId}) {
  if (!token) throw new Error('Sign in as a candidate to use live workspace APIs.');
  const post = (path, body, signal) => request(path, {method:'POST', token, body, signal});
  const pathFor = (id, action) => `/workspaces/${encodeURIComponent(id)}/${action}`;
  return {
    mode:'api',
    async open(signal) { return normalizeSession(await post('/workspaces', {assessmentId, taskId:taskId || null}, signal)); },
    async run({workspaceId, files}, signal) { return normalizeResult(await post(pathFor(workspaceId,'run'), {files:snapshotFiles(files)}, signal)); },
    async submit({workspaceId, files}, signal) {
      const response = await post(pathFor(workspaceId,'submit'), {files:snapshotFiles(files)}, signal);
      const submissionId=response?.submissionId ?? response?.submission_id;
      if (!submissionId || response.status !== 'submitted') throw new Error('Submission was not confirmed by the server.');
      return {simulated:false, submissionId, run:response.run ? normalizeResult(response.run) : null, message:`Submission confirmed: ${submissionId}`};
    },
  };
}
