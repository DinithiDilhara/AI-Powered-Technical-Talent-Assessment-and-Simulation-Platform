import { normalizeFiles, snapshotFiles } from './workspaceModel.js';

export function normalizeSession(response) {
  if (!response?.workspaceId || !response.task?.title || !Array.isArray(response.task.instructions)) {
    throw new Error('Invalid workspace response: expected workspaceId, task and files.');
  }
  return {workspaceId:String(response.workspaceId), task:response.task, files:normalizeFiles(response.files)};
}
export function normalizeResult(response) {
  if (!response || !['completed','failed','timeout','cancelled'].includes(response.status) || !Array.isArray(response.tests)) {
    throw new Error('Invalid execution response. Confirm the execution API contract.');
  }
  return {status:response.status, simulated:false, stdout:String(response.stdout ?? ''), stderr:String(response.stderr ?? ''), exitCode:response.exitCode ?? null, durationMs:response.durationMs ?? null,
    tests:response.tests.map((test, index) => ({id:String(test.id ?? index), name:String(test.name ?? 'Test case'), status:['passed','failed','skipped'].includes(test.status) ? test.status : 'unknown', message:String(test.message ?? '')}))};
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
      if (!response?.submissionId || response.status !== 'submitted') throw new Error('Submission was not confirmed by the server.');
      return {simulated:false, message:`Submission confirmed: ${response.submissionId}`};
    },
  };
}
