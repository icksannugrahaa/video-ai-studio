import React from 'react';
import { api } from '../api.js';
import Icon from './Icon.jsx';
import { useT } from '../i18n.jsx';

const STORAGE_PREFIX = 'sav-prompt-reviewed-';

export function markPromptReviewed(projectId, prompt) {
  if (!projectId) return;
  try {
    localStorage.setItem(`${STORAGE_PREFIX}${projectId}`, (prompt || '').trim());
  } catch { /* private mode */ }
}

export function getReviewedPrompt(projectId) {
  if (!projectId) return null;
  try {
    return localStorage.getItem(`${STORAGE_PREFIX}${projectId}`);
  } catch {
    return null;
  }
}

export function isPromptReviewed(projectId, prompt) {
  if (!projectId) return false;
  try {
    return localStorage.getItem(`${STORAGE_PREFIX}${projectId}`) === (prompt || '').trim();
  } catch {
    return false;
  }
}

function PromptFixerBody({ result, originalPrompt, draftRef }) {
  const t = useT();
  const [text, setText] = React.useState(draftRef.current);
  const issues = Array.isArray(result.issues) ? result.issues : [];

  function onChange(e) {
    draftRef.current = e.target.value;
    setText(e.target.value);
  }

  return (
    <div className="stack" style={{ gap: 14 }}>
      {result.summary && (
        <div className="alert warn">
          <Icon name="alert" />
          <div>{result.summary}</div>
        </div>
      )}
      {issues.length > 0 && (
        <div className="fixer-issues">
          {issues.map((item, idx) => (
            <div key={idx} className="fixer-issue">
              <strong>{item.title}</strong>
              {item.detail && <div className="small muted">{item.detail}</div>}
            </div>
          ))}
        </div>
      )}
      <label className="field">
        <span>{t('fixer.suggestedLabel')} <span className="hint">— {t('fixer.suggestedHint')}</span></span>
        <textarea rows={5} value={text} onChange={onChange} placeholder={originalPrompt} />
      </label>
    </div>
  );
}

/**
 * Reviews a project prompt with the configured chat model and, if pitfalls are found,
 * shows a modal with the issues and an editable suggested rewrite.
 *
 * mode:
 * - 'beforeStart': silent when clean; fail-open on API errors; offers Keep original / Apply & continue / Cancel.
 * - 'manual': shows an ok toast when clean; shows error toast on failure; offers Apply / Cancel.
 */
export async function reviewAndConfirmPrompt({
  prompt,
  genre = 'auto',
  preset = 'tiktok',
  target_seconds = 30,
  language = 'id-ID',
  profile_id = null,
  dialog,
  toast,
  t,
  mode = 'beforeStart',
}) {
  const original = (prompt || '').trim();
  if (!original) return { action: 'proceed', prompt, reviewed: false };

  let res;
  const ctrl = new AbortController();
  const timeoutMs = 270000;
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    res = await api.post('/projects/review-prompt', {
      prompt: original,
      genre: genre || 'auto',
      preset: preset || 'tiktok',
      target_seconds: Number(target_seconds) || 30,
      language: language || 'id-ID',
      profile_id: profile_id ? Number(profile_id) : null,
    }, { signal: ctrl.signal });
  } catch (err) {
    const msg = err?.name === 'AbortError' ? 'timeout' : err.message;
    if (mode === 'manual') {
      toast(msg, 'bad');
      return { action: 'error', prompt, reviewed: false };
    }
    toast(t('fixer.skipped', { msg }), 'info');
    return { action: 'proceed', prompt, reviewed: false };
  } finally {
    clearTimeout(timer);
  }

  const issues = Array.isArray(res?.issues) ? res.issues : [];
  if (res?.ok || !issues.length) {
    if (mode === 'manual') {
      toast(res?.summary || t('fixer.looksGood'), 'ok');
    }
    return { action: 'ok', prompt, reviewed: true };
  }

  const draft = { current: (res.improved_prompt || original).trim() };
  const choices = mode === 'manual'
    ? [{ value: 'apply', label: t('fixer.apply'), primary: true }]
    : [
      { value: 'keep', label: t('fixer.keepOriginal') },
      { value: 'apply', label: t('fixer.applyAndContinue'), primary: true },
    ];

  const choice = await dialog.choose({
    title: t('fixer.title'),
    wide: true,
    body: <PromptFixerBody result={res} originalPrompt={original} draftRef={draft} />,
    choices,
  });

  if (!choice) return { action: 'cancel', prompt, reviewed: false };
  if (choice === 'apply') {
    const nextPrompt = draft.current.trim() || original;
    return { action: 'apply', prompt: nextPrompt, reviewed: true };
  }
  return { action: 'keep', prompt, reviewed: true };
}
