import React from 'react';
import { api } from '../api.js';

function EnhancerBody({ notes, draftRef, t }) {
  const [text, setText] = React.useState(draftRef.current);
  return (
    <div className="stack" style={{ gap: 14 }}>
      {notes.length > 0 && (
        <ul className="insp-list">{notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
      )}
      <label className="field">
        <span>{t('enhance.resultLabel')} <span className="hint">— {t('fixer.suggestedHint')}</span></span>
        <textarea rows={12} value={text} onChange={(e) => { draftRef.current = e.target.value; setText(e.target.value); }} />
      </label>
    </div>
  );
}

/**
 * Expands a short idea into a structured brief (look, camera, timed beats, MUST/SHOULD/OPTIONAL)
 * and lets the user edit it before applying. Resolves to the new prompt, or null.
 */
export async function enhancePrompt({ prompt, genre, preset, target_seconds, language, profile_id, dialog, toast, t }) {
  const original = (prompt || '').trim();
  if (!original) return null;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 270000);
  let res;
  try {
    res = await api.post('/projects/enhance-prompt', {
      prompt: original, genre: genre || 'auto', preset: preset || 'tiktok',
      target_seconds: Number(target_seconds) || 30, language: language || 'id-ID',
      profile_id: profile_id ? Number(profile_id) : null,
    }, { signal: ctrl.signal });
  } catch (err) {
    toast(err?.name === 'AbortError' ? 'timeout' : err.message, 'bad');
    return null;
  } finally {
    clearTimeout(timer);
  }
  const draft = { current: (res?.enhanced_prompt || original).trim() };
  const choice = await dialog.choose({
    title: t('enhance.title'),
    wide: true,
    body: <EnhancerBody notes={Array.isArray(res?.notes) ? res.notes : []} draftRef={draft} t={t} />,
    choices: [{ value: 'apply', label: t('fixer.apply'), primary: true }],
  });
  if (choice !== 'apply') return null;
  return draft.current.trim() || original;
}
