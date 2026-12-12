export function isCodingChallenge(challenge) {
  const type = `${challenge?.type ?? ''} ${challenge?.format ?? ''} ${challenge?.task_type ?? ''}`;
  return /coding|technical challenge/i.test(type);
}

export function findWorkspaceChallenge(assessment, challengeId) {
  const challenges = assessment?.challenges ?? [];
  if (challengeId) {
    const selected = challenges.find((challenge) => String(challenge.id) === challengeId);
    return isCodingChallenge(selected) ? selected : null;
  }
  return challenges.find(isCodingChallenge) ?? null;
}

function withQuery(path, challenge, preview) {
  const query = new URLSearchParams();
  if (challenge?.id != null) query.set('challengeId', String(challenge.id));
  if (preview) query.set('preview', '1');
  const search = query.toString();
  return search ? `${path}?${search}` : path;
}

export function candidateAssessmentPath(assessmentId, challenge, { preview = false } = {}) {
  return withQuery(
    `/candidate/assessment/${encodeURIComponent(assessmentId)}`,
    challenge,
    preview,
  );
}

export function candidateWorkspacePath(assessmentId, challenge, { preview = false } = {}) {
  if (!isCodingChallenge(challenge)) return null;
  return withQuery(
    `/candidate/assessment/${encodeURIComponent(assessmentId)}/workspace`,
    challenge,
    preview,
  );
}

export function taskForChallenge(challenge, assessment) {
  const nestedTask = challenge?.task && typeof challenge.task === 'object'
    ? challenge.task
    : null;
  const task = nestedTask ? { ...challenge, ...nestedTask } : challenge ?? {};
  const providedInstructions = task.instructions ?? assessment?.instructions;
  const instructions = Array.isArray(providedInstructions)
    ? providedInstructions.map(String).filter((instruction) => instruction.trim())
    : typeof providedInstructions === 'string' && providedInstructions.trim()
      ? providedInstructions.split(/\r?\n/).map((instruction) => instruction.trim()).filter(Boolean)
      : ['Complete the selected coding challenge and explain your approach.'];

  return {
    title: task.title || challenge?.title || 'Coding challenge',
    category: task.category || [assessment?.role, challenge?.type].filter(Boolean).join(' · ') || 'Coding challenge',
    difficulty: task.difficulty || 'Not specified',
    prompt: nestedTask?.prompt
      || nestedTask?.description
      || challenge?.prompt
      || challenge?.description
      || 'No task prompt was provided.',
    instructions,
  };
}
