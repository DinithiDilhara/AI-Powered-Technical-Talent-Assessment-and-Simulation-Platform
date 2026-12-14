import {useEffect, useRef, useState} from 'react';
import {ArrowLeft, Code2, Play, Send} from 'lucide-react';
import {Link, useLocation, useParams} from 'react-router-dom';
import {Button, Empty, Logo} from '../UI.jsx';
import {useStore} from '../../context/useStore.js';
import {apiRequest} from '../../api.js';
import {
  candidateAssessmentPath,
  findWorkspaceChallenge,
  taskForChallenge,
} from './candidateWorkspace.js';
import {getMockWorkspaceFiles, LEGACY_GENERIC_WORKSPACE_FILES} from './mockWorkspaceData.js';
import {
  createFile,
  deleteFile,
  editFile,
  normalizeFiles,
  persistWorkspaceFiles,
  restoreChallengeWorkspaceFiles,
  workspaceStorageKeys,
} from './workspaceModel.js';
import {createDemoService, createHttpWorkspaceService} from './workspaceService.js';
import {WorkspaceConsole, WorkspaceEditor, WorkspaceFileExplorer, WorkspaceTaskInstructions} from './WorkspacePanels.jsx';
import './workspace.css';

export default function EngineeringWorkspace() {
  const {id} = useParams();
  const {search} = useLocation();
  const params = new URLSearchParams(search);
  const preview = params.get('preview') === '1';
  const {assessments, user, token} = useStore();
  const assessment = assessments.find(item => String(item.id) === id);
  const requestedChallengeId = params.get('challengeId') || params.get('taskId');
  const challenge = findWorkspaceChallenge(assessment, requestedChallengeId);
  const demo = preview || import.meta.env.VITE_WORKSPACE_MODE !== 'api';
  if (!assessment || !challenge || (!demo && (user?.role !== 'candidate' || !token))) {
    const description = !assessment
      ? 'This assessment is not available in the current workspace.'
      : !challenge
        ? 'This assessment has no matching coding challenge to open.'
        : 'Sign in as a candidate to access the live workspace.';
    return <div className="ew-unavailable"><Empty title="Workspace unavailable" description={description} action={<Button to={`/candidate/welcome/${encodeURIComponent(id)}${preview?'?preview=1':''}`}>Back to assessment</Button>}/></div>;
  }
  const taskId = String(challenge.id);
  const task = taskForChallenge(challenge, assessment);
  return <Workspace key={`${id}:${taskId}:${demo}:${user?.id ?? 'guest'}`} id={id} taskId={taskId} assessment={assessment} challenge={challenge} task={task} preview={preview} demo={demo} token={token}/>;
}
function Workspace({id,taskId,assessment,challenge,task,preview,demo,token}) {
  const storageKeys = workspaceStorageKeys(id, taskId);
  const storageKey = storageKeys.current;
  const [initialState] = useState(() => {
    if (!demo) return {session:null,error:''};
    const fallbackFiles = normalizeFiles(getMockWorkspaceFiles(id, taskId));
    const restored = restoreChallengeWorkspaceFiles(storageKey, fallbackFiles, {
      legacyKey:storageKeys.legacy,
      legacyStarterFiles:LEGACY_GENERIC_WORKSPACE_FILES,
    });
    return {
      session:{workspaceId:'demo-workspace',task,files:restored.files},
      error:restored.error,
    };
  });
  const [session,setSession] = useState(initialState.session);
  const [activeId,setActiveId] = useState(()=>session?.files[0]?.id ?? null);
  const [tab,setTab] = useState('terminal');
  const [busy,setBusy] = useState('');
  const [error,setError] = useState(initialState.error);
  const [result,setResult] = useState(null);
  const [stale,setStale] = useState(false);
  const [receipt,setReceipt] = useState(null);
  const [activeRun,setActiveRun] = useState(null);
  const [api] = useState(() => demo
    ? createDemoService(task,getMockWorkspaceFiles(id,taskId))
    : createHttpWorkspaceService({request:apiRequest,token,assessmentId:id,taskId,onRunChange:setActiveRun}));
  const operation = useRef(null);
  useEffect(()=>()=>{operation.current?.abort(); operation.current=null;},[]);
  const files = session?.files ?? [];
  const activeFile = files.find(file=>file.id===activeId);
  const receiptLocksEditing = !!receipt && receipt.evaluationRecorded !== false;
  const disabled = !!busy || receiptLocksEditing || !!activeRun;
  const assessmentPath = candidateAssessmentPath(id, challenge, {preview});
  function recordSubmission(response) {
    setReceipt(response);
    if (response.run) {setResult(response.run); setTab('output'); setStale(false);}
    if (response.evaluationRecorded === false) {
      setError('The task was not graded. You can edit these files and explicitly submit a new execution to retry.');
    }
  }
  async function perform(action) {
    if (operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy(action); setError('');
    if (action==='run') {setTab('output'); setResult(null); setStale(false);}
    try {
      if (action==='open') {
        const opened = await api.open(controller.signal);
        if (!controller.signal.aborted) {setSession(opened); setActiveId(opened.files[0]?.id ?? null);}
      } else if (action==='run') {
        const response = await api.run({workspaceId:session.workspaceId, files},controller.signal);
        if (!controller.signal.aborted) setResult(response);
      } else if (action==='submit') {
        const response = await api.submit({workspaceId:session.workspaceId, files},controller.signal);
        if (!controller.signal.aborted) recordSubmission(response);
      } else if (action==='resume') {
        const submission = activeRun?.action === 'submit';
        const response = await api.resume(controller.signal);
        if (!controller.signal.aborted) {
          if (submission) recordSubmission(response);
          else setResult(submission ? response.run : response);
        }
      }
    } catch(err) {if (!controller.signal.aborted) setError(err?.message || 'The workspace request failed.');}
    finally {if (operation.current===controller) {operation.current=null; setBusy('');}}
  }
  async function cancelRun() {
    operation.current?.abort();
    const controller = new AbortController();
    operation.current = controller;
    setBusy('cancel'); setError('');
    try {
      await api.cancel(controller.signal);
      if (!controller.signal.aborted) setError('Cancellation requested. Resume this run to retrieve its final status.');
    } catch (err) {
      if (!controller.signal.aborted) setError(err?.message || 'Cancellation could not be confirmed. Resume or retry cancellation.');
    } finally {
      if (operation.current===controller) {operation.current=null; setBusy('');}
    }
  }
  function updateFiles(next) {
    setSession(previous=>({...previous,files:next}));
    if(result) setStale(true);
    if(demo) {
      try {persistWorkspaceFiles(storageKey,next);}
      catch {setError('Workspace files could not be saved in this browser tab.');}
    }
  }
  function add(path) {if(disabled) return; const file=createFile(files,path); updateFiles([...files,file]); setActiveId(file.id);}
  function remove(fileId) {if(disabled) return; const next=deleteFile(files,fileId,activeId); updateFiles(next.files); setActiveId(next.activeId);}
  function change(content) {if(disabled || !activeFile) return; updateFiles(editFile(files,activeId,content));}
  function submit() {if(window.confirm(demo?'Continue with this simulated submission? No code will be sent to the backend.':'Submit these files for this task? Submit the complete assessment separately.')) void perform('submit');}
  return <div className="engineering-workspace">
    <header className="ew-header">
      <div className="ew-brand"><Logo/><span className="ew-header-divider"/><Link className="ew-back-link" to={assessmentPath}><ArrowLeft size={15}/>Candidate assessment</Link></div>
      <div className="ew-assessment-title"><span className="ew-header-kicker">ENGINEERING WORKSPACE</span><h1>{assessment?.title || 'Engineering assessment'}</h1></div>
      <div className="ew-header-actions">{demo ? <span className="ew-simulation-notice">Code execution and submission are simulated until backend integration.</span> : <span className="ew-mock-badge">API MODE</span>}
        <Button type="button" variant="outline" disabled={disabled || !session || !files.length} onClick={()=>void perform('run')}><Play size={15}/>{busy==='run'?'Running…':'Run Code'}</Button>
        <Button type="button" disabled={disabled || !session || !files.length} onClick={submit}><Send size={15}/>{busy==='submit'?'Submitting…':receiptLocksEditing?'Submitted':'Submit'}</Button>
        {!demo && activeRun && <>
          <Button type="button" variant="outline" disabled={!!busy} onClick={()=>void perform('resume')}>Resume run</Button>
          {activeRun.action === 'run' && <Button type="button" variant="outline" disabled={busy==='cancel'} onClick={()=>void cancelRun()}>{busy==='cancel'?'Cancelling…':'Cancel run'}</Button>}
        </>}
      </div>
    </header>
    <main className="ew-main">
      {error && <div className="ew-notice ew-error" role="alert">{error}</div>}
      {receipt && <div className="ew-notice" role="status">{receipt.message}{receiptLocksEditing && ' Editing is locked for this session.'}</div>}
      {session ? <div className="ew-grid">
        <WorkspaceFileExplorer files={files} activeFileId={activeId} onSelectFile={setActiveId} onCreate={add} onDelete={remove} disabled={disabled} demo={demo}/>
        <WorkspaceEditor file={activeFile} onChange={change} disabled={disabled}/>
        <WorkspaceTaskInstructions task={session.task} duration={assessment?.duration}/>
        <WorkspaceConsole activeTab={tab} onTabChange={setTab} files={files} demo={demo} result={result} busy={busy} error={error} stale={stale}/>
      </div> : <div className="ew-open"><p>Open your assigned workspace through the backend. No local fallback is used in API mode.</p><Button disabled={!!busy} onClick={()=>void perform('open')}>{busy==='open'?'Opening…':'Open workspace'}</Button></div>}
      {!demo && <p className="ew-preview-notice"><Code2 size={14}/>Run and Submit send complete file snapshots. Workspace lifecycle is owned by the backend.</p>}
    </main>
  </div>;
}
