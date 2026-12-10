import Editor, {loader} from '@monaco-editor/react';
import * as monaco from 'monaco-editor';
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker';
import JsonWorker from 'monaco-editor/esm/vs/language/json/json.worker?worker';
import CssWorker from 'monaco-editor/esm/vs/language/css/css.worker?worker';
import HtmlWorker from 'monaco-editor/esm/vs/language/html/html.worker?worker';
import TsWorker from 'monaco-editor/esm/vs/language/typescript/ts.worker?worker';

self.MonacoEnvironment = {getWorker(_moduleId, label) {
  if (label === 'json') return new JsonWorker();
  if (['css','scss','less'].includes(label)) return new CssWorker();
  if (['html','handlebars','razor'].includes(label)) return new HtmlWorker();
  if (['typescript','javascript'].includes(label)) return new TsWorker();
  return new EditorWorker();
}};
loader.config({monaco});

export default function MonacoPane({file, onChange, disabled}) {
  return <Editor key={file.id} path={`file:///workspace/${file.path}`} value={file.content} language={file.language}
    theme="vs-dark" height="100%" loading={<p className="ew-state">Loading local Monaco Editor…</p>}
    onChange={value => onChange(value ?? '')}
    options={{automaticLayout:true, readOnly:disabled, minimap:{enabled:false}, fontSize:13, tabSize:2, scrollBeyondLastLine:false, wordWrap:'off', accessibilitySupport:'auto', ariaLabel:`Edit ${file.path}`}} />;
}
