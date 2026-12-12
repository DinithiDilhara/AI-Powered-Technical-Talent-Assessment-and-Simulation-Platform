import {useEffect, useRef} from 'react';
import {Terminal} from '@xterm/xterm';
import {FitAddon} from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import {demoCommand} from './workspaceModel.js';

function safeText(value) {
  // Strip escape/control sequences from file output; do not interpret file text as terminal commands.
  return Array.from(String(value)).filter(char => char === '\n' || char === '\t' || (char.charCodeAt(0) >= 32 && !(char.charCodeAt(0) >= 127 && char.charCodeAt(0) <= 159))).join('').replace(/\r?\n/g,'\r\n');
}
export default function WorkspaceTerminal({files, demo, visible}) {
  const host = useRef(null);
  const latestFiles = useRef(files);
  const fitRef = useRef(null);
  useEffect(() => {latestFiles.current = files;}, [files]);
  useEffect(() => {
    let term;
    let observer;
    let subscription;
    let fit;
    const frame = requestAnimationFrame(() => {
      const element = host.current;
      if (!element) return;
      term = new Terminal({cursorBlink:demo, fontSize:12, fontFamily:'monospace', scrollback:500, convertEol:true, disableStdin:!demo, theme:{background:'#151413', foreground:'#e6dbd0', cursor:'#ffb182'}});
      fit = new FitAddon();
      term.loadAddon(fit);
      term.open(element);
      fitRef.current = fit;
      const resize = () => {if (element.clientWidth > 0 && element.clientHeight > 0) fit.fit();};
      observer = new ResizeObserver(resize);
      observer.observe(element);
      resize();
      const prompt = () => term.write('\r\n\x1b[33mlocal:/workspace$\x1b[0m ');
      term.writeln(demo ? 'SIMULATED TERMINAL — no Docker shell. Type help.' : 'Live terminal unavailable: awaiting the agreed authenticated PTY transport.');
      if (demo) prompt();
      let input = '';
      subscription = term.onData(data => {
        if (!demo) return;
        for (const char of data.startsWith('\x1b') ? '' : data) {
          if (char === '\r' || char === '\n') {
            const output = demoCommand(input, latestFiles.current);
            input = '';
            if (output === null) {term.clear(); term.write('\x1b[2J\x1b[H');}
            else if (output) term.write(`\r\n${safeText(output).slice(0,16000)}`);
            prompt();
          } else if (char === '\x7f' || char === '\b') {
            if (input.length) {input = input.slice(0,-1); term.write('\b \b');}
          } else if (char === '\x03') {input = ''; term.write('^C'); prompt();}
          else if (char >= ' ' && char <= '~' && input.length < 256) {input += char; term.write(char);}
        }
      });
    });
    return () => {
      cancelAnimationFrame(frame);
      subscription?.dispose();
      observer?.disconnect();
      fitRef.current = null;
      term?.dispose();
    };
  }, [demo]);
  useEffect(() => {if (visible && host.current?.clientWidth) fitRef.current?.fit();}, [visible]);
  return <div className="ew-terminal-host" ref={host} aria-label={demo ? 'Simulated terminal' : 'Disconnected terminal'} />;
}
