import React, { useEffect, useState } from 'react';
import Dialog from './Dialog';

interface Question {
  title: string;
  body: string;
  /** What the button does, such as "Delete monitor". */
  action: string;
}

let show: ((question: Question, answer: (yes: boolean) => void) => void) | null = null;

/** Ask before something is lost. Resolves to true only if the person chooses the action. */
export const confirmAction = (question: Question): Promise<boolean> =>
  new Promise(resolve => {
    if (show) show(question, resolve);
    else resolve(window.confirm(`${question.title}\n\n${question.body}`));
  });

/** Rendered once, by App. */
export const ConfirmDialog: React.FC = () => {
  const [open, setOpen] = useState<{ question: Question; answer: (yes: boolean) => void } | null>(null);

  useEffect(() => {
    show = (question, answer) => setOpen({ question, answer });
    return () => { show = null; };
  }, []);

  const reply = (yes: boolean) => {
    open?.answer(yes);
    setOpen(null);
  };

  return (
    <Dialog isOpen={open !== null} onClose={() => reply(false)} aria-labelledby="confirm-title" className="modal-content" style={{ width: '440px', padding: '24px' }}>
      <h2 id="confirm-title" style={{ margin: 0, fontSize: '20px', fontWeight: 600, overflowWrap: 'anywhere' }}>{open?.question.title}</h2>
      <p style={{ margin: '8px 0 24px', fontSize: '14px', color: 'var(--text-secondary)' }}>{open?.question.body}</p>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
        <button type="button" className="secondary" onClick={() => reply(false)}>Cancel</button>
        <button type="button" className="primary is-danger" onClick={() => reply(true)}>{open?.question.action}</button>
      </div>
    </Dialog>
  );
};
