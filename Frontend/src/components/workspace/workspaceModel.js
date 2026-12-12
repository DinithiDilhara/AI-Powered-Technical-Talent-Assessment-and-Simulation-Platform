const LANGUAGES = {js:'javascript', mjs:'javascript', cjs:'javascript', jsx:'javascript', ts:'typescript', tsx:'typescript', py:'python', java:'java', c:'c', h:'c', cpp:'cpp', json:'json', md:'markdown', html:'html', css:'css', sh:'shell', txt:'plaintext'};
export function languageFor(path) {
  return LANGUAGES[path.split('.').pop().toLowerCase()] || 'plaintext';
}
export function validPath(value) {
  const path = String(value).trim();
  if (!path || path.length > 160 || !path.split('/').every(part => /^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$/.test(part) && !part.endsWith('.') && !/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part))) {
    throw new Error('Use a relative file path such as src/helper.js (letters, digits, _, -, and dots).');
  }
  return path;
}
export function createFile(files, rawPath, content = '') {
  const path = validPath(rawPath);
  const lower = path.toLowerCase();
  if (files.some(file => {
    const current = file.path.toLowerCase();
    return current === lower || current.startsWith(`${lower}/`) || lower.startsWith(`${current}/`);
  })) throw new Error('This file or folder path conflicts with an existing file.');
  if (files.length >= 100) throw new Error('The workspace supports up to 100 files.');
  return {id:path, path, name:path.split('/').pop(), language:languageFor(path), content:String(content)};
}
export function normalizeFiles(files) {
  if (!Array.isArray(files)) throw new Error('Workspace response is missing its file list.');
  return files.reduce((list, file) => [...list, createFile(list, file.path, Array.isArray(file.content) ? file.content.join('\n') : file.content ?? '')], []);
}
export function editFile(files, id, content) {
  return files.map(file => file.id === id ? {...file, content} : file);
}
export function deleteFile(files, id, activeId) {
  const remaining = files.filter(file => file.id !== id);
  return {files:remaining, activeId:remaining.some(file => file.id === activeId) ? activeId : remaining[0]?.id ?? null};
}
export function snapshotFiles(files) {
  return files.map(({path, content}) => ({path, content}));
}
export function workspaceStorageKeys(assessmentId, challengeId) {
  const suffix = `${encodeURIComponent(String(assessmentId))}_${encodeURIComponent(String(challengeId))}`;
  return {
    current: `tf_workspace_v2_${suffix}`,
    legacy: `tf_workspace_${suffix}`,
  };
}
export function restoreWorkspaceFiles(key, fallbackFiles, storage = globalThis.sessionStorage) {
  try {
    const saved = storage?.getItem(key);
    return saved
      ? {files:normalizeFiles(JSON.parse(saved)), error:''}
      : {files:fallbackFiles, error:''};
  } catch {
    return {
      files:fallbackFiles,
      error:'Saved workspace files could not be restored; starter files were loaded.',
    };
  }
}
export function restoreChallengeWorkspaceFiles(key, fallbackFiles, {
  legacyKey,
  legacyStarterFiles = [],
  storage = globalThis.sessionStorage,
} = {}) {
  let saved;
  try {
    saved = storage?.getItem(key);
  } catch {
    return {
      files:fallbackFiles,
      error:'Saved workspace files could not be read; starter files were loaded.',
    };
  }
  const restored = saved
    ? restoreWorkspaceFiles(key, fallbackFiles, storage)
    : {files:fallbackFiles, error:''};
  if (!legacyKey) return restored;

  let previous;
  try {
    previous = storage?.getItem(legacyKey);
  } catch {
    return {
      ...restored,
      error:[restored.error, 'Previous workspace files could not be checked and were left untouched.'].filter(Boolean).join(' '),
    };
  }
  if (!previous) return restored;

  try {
    const previousFiles = normalizeFiles(JSON.parse(previous));
    const genericFiles = normalizeFiles(legacyStarterFiles);
    if (JSON.stringify(snapshotFiles(previousFiles)) === JSON.stringify(snapshotFiles(genericFiles))) {
      return restored;
    }
  } catch {
    return {
      ...restored,
      warning:'Previous workspace files were preserved but could not be checked for challenge compatibility.',
      backup:previous,
    };
  }

  return {
    ...restored,
    warning:'Previous workspace edits were preserved because they do not match this challenge.',
    backup:previous,
  };
}
export function persistWorkspaceFiles(key, files, storage = globalThis.sessionStorage) {
  storage?.setItem(key, JSON.stringify(snapshotFiles(files)));
}
// Demo-only commands. No shell, browser eval, host or network access.
export function demoCommand(input, files) {
  const command = input.trim();
  if (!command) return '';
  if (command === 'clear') return null;
  if (command === 'help') return 'Available commands: help, pwd, ls, cat <relative-path>, clear. Code and shell execution are disabled.';
  if (command === 'pwd') return '/workspace (simulated)';
  if (command === 'ls') return files.map(file => file.path).sort().join('\n') || '(empty)';
  if (command.startsWith('cat ')) {
    const file = files.find(file => file.path === command.slice(4).trim());
    return file ? file.content : 'File not found.';
  }
  return 'Unavailable. Docker terminal transport is not connected. Type help.';
}
