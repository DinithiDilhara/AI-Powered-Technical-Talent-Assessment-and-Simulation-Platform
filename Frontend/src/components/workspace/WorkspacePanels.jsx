import {Component, lazy, Suspense, useState} from 'react';
import {ClipboardCheck, FileCode2, FileText, Folder, Plus, TerminalSquare, Trash2} from 'lucide-react';
import WorkspaceTerminal from './WorkspaceTerminal.jsx';
const MonacoPane = lazy(() => import('./MonacoPane.jsx'));

export function WorkspaceFileExplorer({files, activeFileId, onSelectFile, onCreate, onDelete, disabled, demo}) {
  const [path,setPath] = useState('');
  const [error,setError] = useState('');
  const groups = [...new Set(files.map(file => file.path.includes('/') ? file.path.slice(0,file.path.lastIndexOf('/')) : ''))].sort();
  function add(event) {
    event.preventDefault();
    try {onCreate(path); setPath(''); setError('');} catch (err) {setError(err.message);}
  }
  return <section className="ew-panel ew-explorer" aria-labelledby="ew-explorer-title">
    <div className="ew-panel-heading"><h2 id="ew-explorer-title">File Explorer</h2><span className="ew-panel-kicker">{demo ? 'LOCAL' : 'SESSION'}</span></div>
    <form className="ew-file-form" onSubmit={add}>
      <label htmlFor="ew-new-path">New file</label>
      <div className="ew-file-input"><input id="ew-new-path" value={path} disabled={disabled} maxLength={160} onChange={e => setPath(e.target.value)} placeholder="src/helper.js" autoComplete="off"/><button type="submit" disabled={disabled || !path.trim()} title="Create file" aria-label="Create file"><Plus size={16}/></button></div>
      {error && <p role="alert" className="ew-error">{error}</p>}
    </form>
    <div className="ew-file-tree">
      <div className="ew-folder-row"><Folder size={15}/><span>workspace</span></div>
      {groups.map(group => <div key={group || '/'}>
        {group && <div className="ew-folder-row ew-folder-nested"><Folder size={15}/><span title={group}>{group}</span></div>}
        {files.filter(file => (file.path.includes('/') ? file.path.slice(0,file.path.lastIndexOf('/')) : '') === group).map(file => <div className="ew-file-item" key={file.id}>
          <button type="button" className={`ew-file-row ${file.id === activeFileId ? 'is-active' : ''}`} aria-pressed={file.id === activeFileId} onClick={() => onSelectFile(file.id)} title={file.path}>
            {file.language === 'markdown' ? <FileText size={15}/> : <FileCode2 size={15}/>}<span>{file.name}</span>
          </button>
          <button type="button" className="ew-delete-file" title={`Delete ${file.path}`} aria-label={`Delete ${file.path}`} disabled={disabled} onClick={() => {if (window.confirm(`Delete ${file.path}?`)) onDelete(file.id);}}><Trash2 size={13}/></button>
        </div>)}
      </div>)}
      {!files.length && <p className="ew-state">No files. Create a file to start editing.</p>}
    </div>
    <p className="ew-panel-note">{demo ? 'File edits are saved in this browser tab; they are not sent to the server.' : 'Files are sent as a snapshot on Run or Submit.'}</p>
  </section>;
}

class EditorBoundary extends Component {
  state = {failed:false};
  static getDerivedStateFromError() {return {failed:true};}
  render() {return this.state.failed ? this.props.fallback : this.props.children;}
}
export function WorkspaceEditor({file, onChange, disabled}) {
  const [plain,setPlain] = useState(false);
  const fallback = file && <div className="ew-fallback-editor"><p className="ew-state">Plain-text editor fallback (Monaco unavailable or switched off).</p><textarea aria-label={`Edit ${file.path}`} value={file.content} disabled={disabled} spellCheck={false} onChange={e=>onChange(e.target.value)}/></div>;
  return <section className="ew-panel ew-editor" aria-label="Code editor">
    <div className="ew-editor-toolbar"><div className="ew-editor-tab"><FileCode2 size={15}/><span title={file?.path}>{file?.path || 'No active file'}</span></div>
      <button className="ew-small-button" type="button" onClick={()=>setPlain(!plain)}>{plain ? 'Use Monaco' : 'Plain text'}</button></div>
    <div className="ew-editor-content ew-editor-live">
      {!file ? <p className="ew-state">Select or create a file to begin.</p> : plain ? fallback : <EditorBoundary key={file.id} fallback={fallback}><Suspense fallback={<p className="ew-state">Loading Monaco Editor…</p>}><MonacoPane file={file} onChange={onChange} disabled={disabled}/></Suspense></EditorBoundary>}
    </div>
  </section>;
}
export function WorkspaceTaskInstructions({task, duration, demo}) {
  return <section className="ew-panel ew-instructions" aria-labelledby="ew-task-title">
    <div className="ew-panel-heading"><h2>Assessment task</h2>{demo && <span className="ew-mock-badge">SIMULATED</span>}</div>
    <h3 id="ew-task-title">{task.title}</h3>
    <div className="ew-task-meta">{[task.category,task.difficulty,duration ? `${duration} min` : null].filter(Boolean).map((label,i)=><span key={i}>{label}</span>)}</div>
    <p className="ew-task-prompt">{task.prompt}</p><h4>Instructions</h4><ol className="ew-instructions-list">{task.instructions.map((instruction,i)=><li key={i}>{instruction}</li>)}</ol>
    <div className="ew-task-note"><ClipboardCheck size={16}/><span>{demo ? 'Task details are from the selected assessment. Code execution and evaluation are not connected.' : 'Only public task instructions are displayed. Evaluation is performed by the server.'}</span></div>
  </section>;
}
export function WorkspaceConsole({activeTab,onTabChange,files,demo,result,busy,error,stale}) {
  const tabs = [{id:'terminal',label:'Terminal',Icon:TerminalSquare},{id:'output',label:'Output',Icon:FileText},{id:'tests',label:'Test results',Icon:ClipboardCheck}];
  function navigateTab(event,index) {
    let target;
    if (event.key === 'ArrowRight') target = (index+1)%tabs.length;
    else if (event.key === 'ArrowLeft') target = (index+tabs.length-1)%tabs.length;
    else if (event.key === 'Home') target = 0;
    else if (event.key === 'End') target = tabs.length-1;
    else return;
    event.preventDefault(); onTabChange(tabs[target].id); document.getElementById(`ew-tab-${tabs[target].id}`)?.focus();
  }
  return <section className="ew-panel ew-console" aria-label="Terminal and results">
    <div className="ew-console-tabs" role="tablist" aria-label="Workspace output">{tabs.map(({id,label,Icon},i)=><button type="button" key={id} className={`ew-console-tab ${activeTab===id?'is-active':''}`} role="tab" aria-selected={activeTab===id} tabIndex={activeTab===id?0:-1} aria-controls={`ew-panel-${id}`} id={`ew-tab-${id}`} onClick={()=>onTabChange(id)} onKeyDown={event=>navigateTab(event,i)}><Icon size={15}/>{label}</button>)}</div>
    <div className="ew-console-content ew-terminal-panel" id="ew-panel-terminal" role="tabpanel" aria-labelledby="ew-tab-terminal" hidden={activeTab!=='terminal'}><WorkspaceTerminal files={files} demo={demo} visible={activeTab==='terminal'}/></div>
    <div className="ew-console-content ew-result-panel" id="ew-panel-output" role="tabpanel" aria-labelledby="ew-tab-output" hidden={activeTab!=='output'}>
      {busy==='run' ? <p role="status">{demo?'Loading example output…':'Executing on server…'}</p> : error ? <p role="alert" className="ew-error">{error}</p> : result ? <><p className="ew-result-summary">{result.simulated?'SIMULATED EXAMPLE — code was NOT executed':`Execution: ${result.status}`}{stale?' · Previous file snapshot':''}{result.exitCode!=null?` · Exit: ${result.exitCode}`:''}{result.durationMs!=null?` · ${result.durationMs} ms`:''}</p><h4>Standard output</h4><pre>{result.stdout || '(empty)'}</pre><h4>Standard error</h4><pre className={result.stderr?'ew-error':''}>{result.stderr || '(empty)'}</pre></> : <p>No execution output yet. Select Run Code.</p>}
    </div>
    <div className="ew-console-content ew-result-panel" id="ew-panel-tests" role="tabpanel" aria-labelledby="ew-tab-tests" hidden={activeTab!=='tests'}>
      {busy==='run' ? <p role="status">Waiting for results…</p> : error ? <p role="alert" className="ew-error">{error}</p> : result ? <><p className="ew-result-summary">{result.simulated?'EXAMPLE TEST RESULTS — not evaluated':`${result.tests.filter(test=>test.status==='passed').length}/${result.tests.length} passed`}{stale?' · Previous file snapshot':''}</p>{result.tests.length ? result.tests.map((test,i)=><div className="ew-test-row" key={`${test.id}-${i}`}><span className={`ew-test-status ${test.status}`}>{result.simulated?'Example ':''}{test.status}</span><span>{test.name}{test.message && <small>{test.message}</small>}</span></div>) : <p>No test cases returned.</p>}</> : <p>No test results yet.</p>}
    </div>
  </section>;
}
