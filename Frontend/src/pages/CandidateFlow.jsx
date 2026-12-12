import { useEffect, useState } from 'react';
import {
  ArrowRight,
  Check,
  ChevronLeft,
  ChevronRight,
  Clock3,
  Code2,
  FileText,
  Info,
  Lightbulb,
  Send,
  Sparkles,
  Timer,
} from 'lucide-react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { Button, Empty, Field, Logo, Pill } from '../components/UI.jsx';
import {
  candidateAssessmentPath,
  candidateWorkspacePath,
} from '../components/workspace/candidateWorkspace.js';
import { uid } from '../context/assessmentUtils.js';
import { useStore } from '../context/useStore.js';

export function CandidateWelcome() {
  const { id } = useParams();
  const location = useLocation();
  const preview = new URLSearchParams(location.search).get('preview') === '1';
  const { assessments, user, candidates } = useStore();
  const assessment = assessments.find((item) => item.id === id);
  const candidate = candidates.find(
    (item) => item.email === user?.email && item.assessmentId === id,
  );

  if (!assessment) {
    return (
      <div className="candidate-shell">
        <Empty
          title="Assessment unavailable"
          description="Check that the invitation link is correct."
          action={<Button to="/">Home</Button>}
        />
      </div>
    );
  }

  return (
    <div className="candidate-page">
      <header className="candidate-header shell">
        <Logo />
        <div>
          <span className="workspace-label">CANDIDATE WORKSPACE</span>
          <Link to="/">
            Exit <ArrowRight size={15} />
          </Link>
        </div>
      </header>
      <main className="candidate-shell">
        <div className="candidate-welcome">
          <span className="eyebrow">YOUR ASSESSMENT STARTS HERE</span>
          <h1>
            A chance to show
            <br />
            <em>how you think.</em>
          </h1>
          <p>
            Great work starts with clear expectations. Take a moment to review
            what is ahead, then get started when you are ready.
          </p>
        </div>
        <div className="candidate-info">
          <div className="panel padded">
            <span className="eyebrow">ASSESSMENT OVERVIEW</span>
            <h2>{assessment.title}</h2>
            <p className="muted">
              {assessment.description ||
                'A practical technical assessment designed to evaluate your approach.'}
            </p>
            <div className="candidate-facts">
              <span>
                <Clock3 size={18} /> {assessment.duration} minutes
              </span>
              <span>
                <FileText size={18} /> {assessment.challenges.length} challenges
              </span>
              <span>
                <Sparkles size={18} /> AI {assessment.aiEnabled ? 'permitted' : 'not permitted'}
              </span>
            </div>
            <h3>Before you begin</h3>
            <div className="instruction-row">
              <span>01</span>
              <p>Read every challenge and explain your reasoning clearly.</p>
            </div>
            <div className="instruction-row">
              <span>02</span>
              <p>
                {assessment.instructions || 'Complete this assessment independently.'}
              </p>
            </div>
            <div className="instruction-row">
              <span>03</span>
              <p>
                Only submit when you are satisfied with your answers. Responses
                are stored in your current browser.
              </p>
            </div>
            <Button
              to={candidateAssessmentPath(assessment.id, null, { preview })}
              icon
              className="full"
            >
              Begin assessment
            </Button>
            <small className="workspace-note">
              Timing is indicative; the system does not enforce a time limit.
            </small>
          </div>
          <aside className="candidate-tip">
            <span className="feature-icon">
              <Lightbulb size={21} />
            </span>
            <h3>Your thinking matters.</h3>
            <p>
              We care about the decisions you make, the tradeoffs you consider,
              and how you communicate your ideas.
            </p>
            <hr />
            <span>ASSESSMENT BY</span>
            <b>TalentForge Hiring Team</b>
            <span>Assigned candidate</span>
            <b>{candidate?.name || user?.name || 'Candidate'}</b>
          </aside>
        </div>
      </main>
    </div>
  );
}

export function CandidateAssessment() {
  const { id } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const preview = new URLSearchParams(location.search).get('preview') === '1';
  const requestedChallengeId = new URLSearchParams(location.search).get('challengeId');
  const {
    assessments,
    candidates,
    user,
    setCandidates,
    setSubmissions,
    setToast,
    submissions,
  } = useStore();
  const assessment = assessments.find((item) => item.id === id);
  const storageKey = `tf_answer_${id}`;
  const [answers, setAnswers] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem(storageKey)) || {};
    } catch {
      return {};
    }
  });
  const initialChallengeIndex = assessment?.challenges.findIndex(
    (item) => String(item.id) === requestedChallengeId,
  );
  const [current, setCurrent] = useState(() => Math.max(0, initialChallengeIndex ?? 0));
  const [name, setName] = useState(user?.name || '');
  const [email, setEmail] = useState(user?.email || '');
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    localStorage.setItem(storageKey, JSON.stringify(answers));
  }, [answers, storageKey]);

  if (!assessment) {
    return (
      <div className="candidate-shell">
        <Empty
          title="Assessment unavailable"
          action={<Button to="/">Home</Button>}
        />
      </div>
    );
  }

  const questions = assessment.challenges;
  const challenge = questions[current];
  const workspacePath = candidateWorkspacePath(id, challenge, { preview });
  const answeredCount = questions.filter(
    (item) => (answers[item.id] || '').trim(),
  ).length;

  const finish = () => {
    if (!name.trim() || !/^\S+@\S+\.\S+$/.test(email)) {
      setError('Enter your name and a valid email to submit.');
      return;
    }
    if (
      submissions.some(
        (submission) =>
          submission.assessmentId === id &&
          submission.email.toLowerCase() === email.toLowerCase(),
      )
    ) {
      setError('A submission from this email already exists in this browser.');
      return;
    }

    const existingCandidate = candidates.find(
      (item) =>
        item.email.toLowerCase() === email.toLowerCase() &&
        item.assessmentId === id,
    );
    const candidateId = existingCandidate?.id || uid('CAN');
    setSubmissions((previous) => [
      {
        id: uid('SUB'),
        assessmentId: id,
        candidateId,
        email,
        name,
        answers,
        submittedAt: new Date().toISOString(),
      },
      ...previous,
    ]);

    if (existingCandidate) {
      setCandidates((previous) =>
        previous.map((item) =>
          item.id === existingCandidate.id
            ? { ...item, status: 'Completed', score: null }
            : item,
        ),
      );
    } else {
      setCandidates((previous) => [
        {
          id: candidateId,
          name,
          email,
          role: assessment.title,
          status: 'Completed',
          score: null,
          assessmentId: id,
          invited: new Date().toISOString().slice(0, 10),
        },
        ...previous,
      ]);
    }

    localStorage.removeItem(storageKey);
    setToast('Submission saved to this browser.');
    navigate(`/candidate/success/${id}${preview ? '?preview=1' : ''}`);
  };

  return (
    <div className="candidate-page">
      <header className="candidate-header shell">
        <Logo />
        <div>
          <span className="workspace-label">CANDIDATE WORKSPACE</span>
          <span className="candidate-time">
            <Timer size={17} /> {assessment.duration} min suggested
          </span>
        </div>
      </header>
      <main className="assessment-shell">
        <div className="assessment-intro">
          <div>
            <span className="eyebrow">
              {assessment.role.toUpperCase()} / ASSESSMENT
            </span>
            <h1>{assessment.title}</h1>
            <p>
              Challenge {questions.length ? current + 1 : 0} of {questions.length}
            </p>
          </div>
          <div className="progress-info">
            <span>
              {answeredCount} of {questions.length} answered
            </span>
            <div className="progress-bar">
              <span
                style={{
                  width: `${questions.length ? (answeredCount / questions.length) * 100 : 0}%`,
                }}
              />
            </div>
          </div>
        </div>
        {!questions.length ? (
          <div className="panel padded">
            <Empty
              title="No challenges yet"
              description="Ask the hiring team to add questions to this assessment."
              action={
                <Button to={`/candidate/welcome/${id}${preview ? '?preview=1' : ''}`}>
                  Back
                </Button>
              }
            />
          </div>
        ) : (
          <div className="assessment-workspace">
            <aside className="question-sidebar panel padded">
              <h3>Challenges</h3>
              <p className="muted">Select a challenge to jump to it.</p>
              {questions.map((item, index) => (
                <button
                  key={item.id}
                  className={`question-nav ${index === current ? 'active' : ''}`}
                  onClick={() => setCurrent(index)}
                >
                  <span>
                    {(answers[item.id] || '').trim() ? (
                      <Check size={15} />
                    ) : (
                      String(index + 1).padStart(2, '0')
                    )}
                  </span>
                  <div>
                    {item.title}
                    <small>{item.points} points</small>
                  </div>
                </button>
              ))}
            </aside>
            <section className="question-main panel padded">
              <div className="question-header">
                <span className="eyebrow">
                  CHALLENGE {String(current + 1).padStart(2, '0')}
                </span>
                <Pill>{challenge.type}</Pill>
              </div>
              <h2>{challenge.title}</h2>
              <p className="question-prompt">{challenge.prompt}</p>
              <div className="question-note">
                <Info size={18} /> There is no automatic evaluation in this
                frontend preview.
              </div>
              <Field
                label="Your response"
                hint="Your answer is automatically saved to this browser while you type."
              >
                <textarea
                  rows="5"
                  placeholder="Outline your approach, assumptions, implementation details, and tradeoffs..."
                  value={answers[challenge.id] || ''}
                  onChange={(event) =>
                    setAnswers((previous) => ({
                      ...previous,
                      [challenge.id]: event.target.value,
                    }))
                  }
                />
              </Field>
              <div className="question-actions">
                <Button
                  variant="outline"
                  disabled={current === 0}
                  onClick={() => setCurrent(current - 1)}
                >
                  <ChevronLeft size={17} /> Previous
                </Button>
                {workspacePath && (
                  <Button
                    to={workspacePath}
                    variant="outline"
                  >
                    <Code2 size={16} /> Open Engineering Workspace
                  </Button>
                )}
                {current < questions.length - 1 ? (
                  <Button onClick={() => setCurrent(current + 1)}>
                    Next challenge <ChevronRight size={17} />
                  </Button>
                ) : (
                  <Button onClick={() => setConfirm(true)}>
                    <Check size={17} /> Review & submit
                  </Button>
                )}
              </div>
            </section>
          </div>
        )}
        {confirm && (
          <div className="modal-backdrop" onClick={() => setConfirm(false)}>
            <div
              role="dialog"
              aria-modal="true"
              aria-labelledby="submit-title"
              className="modal"
              onClick={(event) => event.stopPropagation()}
            >
              <span className="eyebrow">FINAL SUBMISSION</span>
              <h2 id="submit-title">Ready to send your work?</h2>
              <p className="muted">
                You answered {answeredCount} of {questions.length} challenges.
                Once submitted, your answers are saved locally in this browser.
              </p>
              <Field label="Your name" required>
                <input
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  placeholder="Your full name"
                />
              </Field>
              <Field label="Your email" required>
                <input
                  type="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="you@example.com"
                />
              </Field>
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              <div className="modal-actions">
                <Button variant="outline" onClick={() => setConfirm(false)}>
                  Keep editing
                </Button>
                <Button onClick={finish}>
                  <Send size={16} /> Submit answers
                </Button>
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}

export function CandidateSuccess() {
  return (
    <div className="candidate-page">
      <header className="candidate-header shell">
        <Logo />
      </header>
      <main className="success-shell">
        <div className="success-check">
          <Check size={38} />
        </div>
        <span className="eyebrow">ASSESSMENT SUBMITTED</span>
        <h1>Your work is in.</h1>
        <p>
          Thank you for taking the time to show your thinking. Your responses
          have been saved only in this browser and have not been sent to the
          hiring team.
        </p>
        <Button to="/" icon>
          Back to TalentForge
        </Button>
      </main>
    </div>
  );
}
