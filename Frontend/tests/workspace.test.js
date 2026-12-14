import test from 'node:test';
import assert from 'node:assert/strict';
import {createFile, deleteFile, demoCommand, editFile, normalizeFiles, snapshotFiles, validPath, languageFor, persistWorkspaceFiles, restoreWorkspaceFiles, restoreChallengeWorkspaceFiles, workspaceStorageKeys} from '../src/components/workspace/workspaceModel.js';
import {createDemoService, createHttpWorkspaceService, normalizeResult, normalizeSession} from '../src/components/workspace/workspaceService.js';
import {getMockWorkspaceFiles, LEGACY_GENERIC_WORKSPACE_FILES} from '../src/components/workspace/mockWorkspaceData.js';

const starter = () => normalizeFiles([{path:'src/main.js',content:['const x = 1;','console.log(x);']},{path:'README.md',content:'Hello'}]);
test('normalizes starter files and detects editor languages',()=>{
 const files=starter(); assert.equal(files[0].content,'const x = 1;\nconsole.log(x);'); assert.equal(files[0].language,'javascript'); assert.equal(languageFor('main.py'),'python'); assert.equal(languageFor('unknown'),'plaintext');
});
test('create supports relative nested paths and does not mutate existing files',()=>{
 const files=starter(); const file=createFile(files,'src/utils/helper.ts'); assert.equal(file.id,'src/utils/helper.ts'); assert.equal(file.language,'typescript'); assert.equal(files.length,2);
});
test('an empty challenge workspace can start with a candidate-created file',()=>{
 const file=createFile([],'src/solution.js'); assert.deepEqual(snapshotFiles([file]),[{path:'src/solution.js',content:''}]);
});
test('rejects traversal, invalid paths, reserved names and case-insensitive conflicts',()=>{
 for(const path of ['../x','/etc/passwd','C:/x','a\\b','a//b','a/..','con.txt','a.','a/.hidden','']) assert.throws(()=>validPath(path));
 for(const path of ['SRC/MAIN.JS','src','README.md/new.js']) assert.throws(()=>createFile(starter(),path));
});
test('edits are isolated to selected file and remain in snapshots',()=>{
 const files=starter(); const edited=editFile(files,'src/main.js','updated'); assert.equal(edited[0].content,'updated'); assert.equal(edited[1].content,'Hello'); assert.notEqual(files[0].content,'updated'); assert.deepEqual(snapshotFiles(edited),[{path:'src/main.js',content:'updated'},{path:'README.md',content:'Hello'}]);
});
test('deletion selects another file or null and preserves non-active selection',()=>{
 const files=starter(); assert.equal(deleteFile(files,'src/main.js','src/main.js').activeId,'README.md'); assert.equal(deleteFile(files,'README.md','src/main.js').activeId,'src/main.js'); assert.equal(deleteFile([files[0]],files[0].id,files[0].id).activeId,null);
});
test('demo workspace edits restore after navigating away and returning in the same browser tab',()=>{
 const values=new Map(); const storage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,String(value))};
 const files=editFile(starter(),'src/main.js','candidate solution');
 persistWorkspaceFiles('assessment-1-task-2',files,storage);
 const restored=restoreWorkspaceFiles('assessment-1-task-2',starter(),storage);
 assert.equal(restored.error,''); assert.equal(restored.files.find(file=>file.path==='src/main.js').content,'candidate solution');
});
test('invalid saved workspace data falls back to starter files with a visible warning',()=>{
 const storage={getItem:()=>'{invalid'};
 const restored=restoreWorkspaceFiles('broken',starter(),storage);
 assert.equal(restored.files.length,2); assert.match(restored.error,/could not be restored/);
});
test('workspace caches are versioned and scoped to both assessment and challenge',()=>{
 const first=workspaceStorageKeys('assessment-1','task-2');
 const otherChallenge=workspaceStorageKeys('assessment-1','task-3');
 const otherAssessment=workspaceStorageKeys('assessment-2','task-2');
 assert.match(first.current,/^tf_workspace_v2_/);
 assert.notEqual(first.current,otherChallenge.current);
 assert.notEqual(first.current,otherAssessment.current);
 assert.notEqual(first.current,first.legacy);
});
test('legacy generic starter files are replaced without changing the old cache',()=>{
 const values=new Map();
 const storage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,String(value))};
 const keys=workspaceStorageKeys('TF-1042','c2');
 const oldValue=JSON.stringify(snapshotFiles(normalizeFiles(LEGACY_GENERIC_WORKSPACE_FILES)));
 values.set(keys.legacy,oldValue);
 const fallback=normalizeFiles(getMockWorkspaceFiles('TF-1042','c2'));
 const restored=restoreChallengeWorkspaceFiles(keys.current,fallback,{
  legacyKey:keys.legacy,legacyStarterFiles:LEGACY_GENERIC_WORKSPACE_FILES,storage,
 });
 assert.deepEqual(restored.files,fallback);
 assert.equal(restored.error,'');
 assert.equal(values.get(keys.legacy),oldValue);
});
test('edited legacy files remain intact and are available as a backup while new starter files load',()=>{
 const values=new Map();
 const storage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,String(value))};
 const keys=workspaceStorageKeys('TF-1042','c2');
 const oldFiles=editFile(normalizeFiles(LEGACY_GENERIC_WORKSPACE_FILES),'src/index.js','candidate edits');
 const oldValue=JSON.stringify(snapshotFiles(oldFiles));
 values.set(keys.legacy,oldValue);
 const fallback=normalizeFiles(getMockWorkspaceFiles('TF-1042','c2'));
 const restored=restoreChallengeWorkspaceFiles(keys.current,fallback,{
  legacyKey:keys.legacy,legacyStarterFiles:LEGACY_GENERIC_WORKSPACE_FILES,storage,
 });
 assert.deepEqual(restored.files,fallback);
 assert.match(restored.warning,/preserved/);
 assert.equal(restored.backup,oldValue);
 assert.equal(values.get(keys.legacy),oldValue);
 const candidateFiles=editFile(fallback,fallback[0].id,'new challenge work');
 persistWorkspaceFiles(keys.current,candidateFiles,storage);
 const revisited=restoreChallengeWorkspaceFiles(keys.current,fallback,{
  legacyKey:keys.legacy,legacyStarterFiles:LEGACY_GENERIC_WORKSPACE_FILES,storage,
 });
 assert.deepEqual(revisited.files,candidateFiles);
 assert.match(revisited.warning,/preserved/);
 assert.equal(revisited.backup,oldValue);
});
test('demo terminal reads current files but never runs arbitrary source or host commands',()=>{
 const files=starter(); assert.match(demoCommand('ls',files),/src\/main.js/); assert.equal(demoCommand('cat README.md',files),'Hello'); assert.equal(demoCommand('clear',files),null); assert.match(demoCommand('node src/main.js',files),/Unavailable/); assert.match(demoCommand('rm -rf /',files),/Unavailable/); assert.equal(demoCommand('cat ../.env',files),'File not found.');
});
test('demo execution returns challenge-neutral examples without claiming evaluation',async()=>{
 const tasks=[{title:'Debug an async flow',instructions:[]},{title:'Implement a retryable task queue',instructions:[]}];
 const results=await Promise.all(tasks.map(async task=>createDemoService(task).run({files:[]})));
 assert.deepEqual(results[0],results[1]);
 for(const result of results){
  assert.equal(result.simulated,true); assert.equal(result.status,'simulated'); assert.equal(result.exitCode,null);
  assert.match(result.stdout,/example output.*not executed/i); assert.match(result.stderr,/example diagnostics.*not executed/i);
  assert.ok(result.tests.length>0); assert.ok(result.tests.every(test=>test.status==='skipped'));
  assert.ok(result.tests.every(test=>/example check/i.test(test.name)&&/not evaluated/i.test(test.message)));
  assert.doesNotMatch(JSON.stringify(result),/queue|retry|passed|failed/i);
 }
 const task=tasks[0]; const api=createDemoService(task,getMockWorkspaceFiles('TF-1042','c2')); const session=await api.open();
 assert.ok(session.files.some(file=>file.path==='src/AsyncSearch.jsx')); assert.equal(session.files.some(file=>file.path==='src/queue.js'),false);
 assert.equal((await api.submit()).simulated,true);
});
test('live service requires token and forwards assessment ID, task ID and file snapshot',async()=>{
 assert.throws(()=>createHttpWorkspaceService({request:()=>{},assessmentId:'1'}),/Sign in/);
 const calls=[]; const request=async(path,options)=>{calls.push([path,options]); return path==='/workspaces'?{workspaceId:'ws/1',task:{title:'Real',instructions:[]},files:[{path:'main.js',content:'code'}]}:path.includes('/run?')?{run_id:options.body.requestId,status:'completed',stdout:'ok',exitCode:0,tests:[{id:1,name:'sample',status:'passed'}]}:{status:'task_submitted',submissionId:'s1',run:{run_id:options.body.requestId,status:'completed',test_results:[]}};};
 const service=createHttpWorkspaceService({request,token:'token',assessmentId:'1',taskId:'2'}); const session=await service.open(); const result=await service.run(session); const receipt=await service.submit(session);
 assert.equal(result.simulated,false); assert.equal(receipt.simulated,false); assert.equal(calls[0][1].token,'token'); assert.deepEqual(calls[0][1].body,{assessmentId:'1',taskId:'2'}); assert.equal(calls[1][0],'/workspaces/ws%2F1/run?wait=false'); assert.deepEqual(calls[1][1].body.files,[{path:'main.js',content:'code'}]); assert.match(calls[1][1].body.requestId,/^[0-9a-f-]{36}$/);
 assert.deepEqual(snapshotFiles(session.files),[{path:'main.js',content:'code'}]);
});

test('backend task descriptions become workspace prompts without replacing other task fields',()=>{
 const response={workspaceId:'w',task:{id:2,title:'Real task',description:'Implement the assigned algorithm.',instructions:['Use standard input.'],category:'Algorithms'},files:[]};
 const session=normalizeSession(response);
 assert.equal(session.task.prompt,response.task.description);
 assert.equal(session.task.category,'Algorithms');
 assert.deepEqual(session.task.instructions,response.task.instructions);
 assert.equal(response.task.prompt,undefined);
 const explicit=normalizeSession({...response,task:{...response.task,prompt:'Explicit prompt'}});
 assert.equal(explicit.task.prompt,'Explicit prompt');
});

test('a validation rejection unlocks editing only after the backend confirms no durable receipt',async()=>{
 for (const action of ['run','submit']) {
  const states=[];const calls=[];let attempts=0;
  const rejected=Object.assign(new Error('Source file exceeds the UTF-8 byte limit'),{status:422});
  const service=createHttpWorkspaceService({token:'t',assessmentId:'1',onRunChange:value=>states.push(value),request:async(path,options)=>{
   calls.push([path,options]);
   if(options.method==='GET') throw Object.assign(new Error('Execution not found'),{status:404});
   if(++attempts===1) throw rejected;
   const run={run_id:options.body.requestId,status:'completed',test_results:[]};
   return action==='submit'?{submissionId:7,status:'task_submitted',run}:run;
  }});
  await assert.rejects(service[action]({workspaceId:'w',files:[{path:'main.py',content:'x'.repeat(100001)}]}),error=>error===rejected);
  assert.equal(states.at(-1),null);
  assert.equal(calls.length,2);
  assert.equal(calls[1][1].method,'GET');assert.equal(calls[1][1].token,'t');
  const receipt=await service[action]({workspaceId:'w',files:[{path:'main.py',content:'corrected'}]});
  assert.equal((receipt.run ?? receipt).status,'completed');
  const posts=calls.filter(([,options])=>options.method==='POST');
  assert.notEqual(posts[0][1].body.requestId,posts[1][1].body.requestId);
  assert.equal(posts[1][1].body.files[0].content,'corrected');
 }
});

test('a rejected POST retains its identity when the backend already holds a pending or final receipt',async()=>{
 for (const status of ['queued','completed']) {
  for (const postStatus of [409,422]) {
   const calls=[];const states=[];let runId;
   const rejected=Object.assign(new Error('Controller rejected or conflicted with admission'),{status:postStatus});
   const service=createHttpWorkspaceService({token:'t',assessmentId:'1',onRunChange:value=>states.push(value),request:async(path,options)=>{
    calls.push([path,options]);
    if(options.method==='POST') {runId=options.body.requestId;throw rejected;}
    return {run_id:runId,status,test_results:[]};
   }});
   await assert.rejects(service.run({workspaceId:'w',files:starter()}),error=>error===rejected);
   assert.equal(states.at(-1).runId,runId);
   await assert.rejects(service.run({workspaceId:'w',files:starter()}),/Resume or cancel/);
   assert.equal(calls.length,2); // Observing a receipt never automatically replays POST.
   if(status==='completed') {
    assert.equal((await service.resume()).runId,runId);
    assert.equal(states.at(-1),null);
    assert.equal(calls.filter(([,options])=>options.method==='POST').length,1);
   }
  }
 }
});

test('a failed receipt probe preserves the original validation error and pending request identity',async()=>{
 for (const probeStatus of [401,403,503,undefined]) {
  const states=[];let calls=0;
  const rejected=Object.assign(new Error('Invalid source snapshot'),{status:422});
  const service=createHttpWorkspaceService({token:'t',assessmentId:'1',onRunChange:value=>states.push(value),request:async(_path,options)=>{
   calls++;
   if(options.method==='POST') throw rejected;
   throw Object.assign(new Error('Receipt probe failed'),{status:probeStatus});
  }});
  await assert.rejects(service.run({workspaceId:'w',files:starter()}),error=>error===rejected);
  assert.ok(states.at(-1)?.runId);
  await assert.rejects(service.run({workspaceId:'w',files:starter()}),/Resume or cancel/);
  assert.equal(calls,2);
 }
});

test('server failures and aborted requests keep their identity without an admission probe or automatic retry',async()=>{
 for (const interrupted of [false,true]) {
  const controller=new AbortController();const states=[];const calls=[];let runId;
  const failure=Object.assign(new Error(interrupted?'Request aborted':'Execution service unavailable'),{status:interrupted?422:503});
  const service=createHttpWorkspaceService({token:'t',assessmentId:'1',onRunChange:value=>states.push(value),request:async(path,options)=>{
   calls.push([path,options]);
   if(options.method==='POST') {
    runId=options.body.requestId;
    if(interrupted) controller.abort();
    throw failure;
   }
   return {run_id:runId,status:'completed',test_results:[]};
  }});
  await assert.rejects(service.run({workspaceId:'w',files:starter()},controller.signal),error=>error===failure);
  assert.equal(calls.length,1);assert.equal(states.at(-1).runId,runId);
  const result=await service.resume();
  assert.equal(result.runId,runId);assert.equal(states.at(-1),null);
  assert.equal(calls.length,2);assert.equal(calls[1][1].method,'GET');
 }
});

test('async execution polls its durable ID and returns only the final result',async()=>{
 const calls=[]; let runId;
 const service=createHttpWorkspaceService({token:'t',assessmentId:'1',pollIntervalMs:0,request:async(path,options)=>{
  calls.push([path,options]);
  if(options.method==='POST') {runId=options.body.requestId; return {run_id:runId,status:'queued',test_results:[]};}
  return {run_id:runId,status:calls.length===2?'running':'completed',test_results:[],stdout:'done'};
 }});
 const result=await service.run({workspaceId:'w',files:starter()});
 assert.equal(result.status,'completed'); assert.equal(result.stdout,'done');
 assert.equal(calls.length,3); assert.equal(calls[1][0],`/workspaces/w/runs/${runId}`);
 assert.equal(calls[1][1].method,'GET'); assert.equal(calls[1][1].token,'t');
});

test('a lost response resumes with the same immutable request instead of creating another run',async()=>{
 const calls=[]; let runId; let attempts=0;
 const originalFiles=starter();
 const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async(path,options)=>{
  calls.push([path,options]);
  if(options.method==='GET') {const error=new Error('not admitted yet');error.status=404;throw error;}
  attempts++;
  if(attempts===1) {runId=options.body.requestId;throw new Error('response lost');}
  return {run_id:runId,status:'completed',test_results:[]};
 }});
 await assert.rejects(service.run({workspaceId:'w',files:originalFiles}),/response lost/);
 originalFiles[0].content='edited after the request';
 await assert.rejects(service.run({workspaceId:'w',files:originalFiles}),/Resume or cancel/);
 const result=await service.resume();
 const posts=calls.filter(([,options])=>options.method==='POST');
 assert.equal(result.runId,runId); assert.equal(posts.length,2);
 assert.equal(posts[1][1].body.requestId,posts[0][1].body.requestId);
 assert.equal(posts[1][1].body.files[0].content,'const x = 1;\nconsole.log(x);');
});

test('aborting polling keeps the run available for authenticated server cancellation',async()=>{
 const controller=new AbortController();const calls=[];let runId;
 const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async(path,options)=>{
  calls.push([path,options]);
  if(options.method==='DELETE') return {status:'cancelling'};
  runId=options.body.requestId;controller.abort();
  return {run_id:runId,status:'running',test_results:[]};
 }});
 await assert.rejects(service.run({workspaceId:'w',files:starter()},controller.signal),{name:'AbortError'});
 const result=await service.cancel();
 assert.equal(result.status,'cancelling');assert.equal(calls.length,2);
 assert.equal(calls[1][0],`/workspaces/w/runs/${runId}`);assert.equal(calls[1][1].token,'t');
});

test('polling rejects a result for another run and never reports it as success',async()=>{
 const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async()=>({run_id:'another-run',status:'completed',test_results:[]})});
 await assert.rejects(service.run({workspaceId:'w',files:starter()}),/did not match/);
});

test('accepted task grading cannot be cancelled through the candidate service',async()=>{
 let calls=0;
 const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async()=>{calls++;throw new Error('response lost');}});
 await assert.rejects(service.submit({workspaceId:'w',files:starter()}),/response lost/);
 await assert.rejects(service.cancel(),/Accepted task grading continues/);
 assert.equal(calls,1);
});

test('unavailable and rejected task receipts preserve acknowledgement without claiming a recorded grade',async()=>{
 for (const status of ['unavailable','rejected']) {
  const requestIds=[];
  const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async(_path,options)=>{
   requestIds.push(options.body.requestId);
   return {submissionId:7,status:'task_submitted',run:{run_id:options.body.requestId,status,test_results:[]}};
  }});
  const input={workspaceId:'w',files:starter()};
  const receipt=await service.submit(input);
  assert.equal(receipt.submissionId,7);assert.equal(receipt.run.status,status);
  assert.equal(receipt.evaluationRecorded,false);
  assert.match(receipt.message,/submission acknowledged/);
  assert.match(receipt.message,/no final grade was recorded/);
  assert.doesNotMatch(receipt.message,/Task evaluation recorded/);
  assert.equal(requestIds.length,1); // Failed grading never triggers an automatic rerun.
  await service.submit(input); // An explicit retry receives a fresh execution identity.
  assert.equal(requestIds.length,2);assert.notEqual(requestIds[0],requestIds[1]);
 }
});

test('lost task receipt is recovered idempotently without finalizing the assessment',async()=>{
 let attempts=0;let runId;const calls=[];
 const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async(path,options)=>{
  calls.push([path,options]);
  if(options.method==='GET') return {run_id:runId,status:'completed',test_results:[]};
  attempts++;runId=options.body.requestId;
  if(attempts===1) throw new Error('response lost');
  return {submissionId:7,status:'task_submitted',run:{run_id:runId,status:'completed',test_results:[]}};
 }});
 await assert.rejects(service.submit({workspaceId:'w',files:starter()}),/response lost/);
 const receipt=await service.resume();
 assert.equal(receipt.submissionId,7);assert.match(receipt.message,/assessment separately/);
 assert.equal(calls.filter(([,options])=>options.method==='POST').length,2);
 assert.equal(calls[0][1].body.requestId,calls[2][1].body.requestId);
});
test('invalid live responses and unconfirmed task submissions are rejected, never replaced with mock success',async()=>{
 assert.throws(()=>normalizeSession({workspaceId:1}),/Invalid/); assert.throws(()=>normalizeResult({status:'simulated',tests:[]}),/Invalid/); const service=createHttpWorkspaceService({token:'t',assessmentId:'1',request:async()=>({status:'pending'})}); await assert.rejects(service.submit({workspaceId:'w',files:[]}),/not confirmed/);
});

test('live execution normalization supports versioned statuses without exposing hidden fields',()=>{
 const result=normalizeResult({
  run_id:'run-1',
  status:'completed',
  stdout:'ok',
  stderr:'',
  exit_code:0,
  duration_ms:25,
  deterministic_score:50,
  test_results:[
   {test_case_id:1,test_name:'visible case',status:'passed',actual_output:'[2]',expected_output:'[2]',earned_points:20,maximum_points:20},
   {test_case_id:2,test_name:null,status:'failed',actual_output:null,expected_output:null,earned_points:0,maximum_points:20,error_message:null},
  ],
 });
 assert.equal(result.runId,'run-1');
 assert.equal(result.exitCode,0);
 assert.equal(result.deterministicScore,50);
 assert.equal(result.tests[0].name,'visible case');
 assert.equal(result.tests[1].name,'Hidden test');
 assert.equal(result.tests[1].actualOutput,null);
 assert.equal(result.tests[1].expectedOutput,null);
 assert.throws(()=>normalizeResult({status:'invented',test_results:[]}),/Invalid/);
});
