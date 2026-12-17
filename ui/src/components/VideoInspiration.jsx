import React from 'react';
import { api } from '../api.js';
import Icon from './Icon.jsx';
import { Button, Dropzone } from './kit.jsx';
import { useT } from '../i18n.jsx';

const POLL_MS = 2000;
const MAX_MB = 200;

function List({ title, items }) {
  if (!items?.length) return null;
  return (
    <div>
      <div className="opt-label">{title}</div>
      <ul className="insp-list">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
    </div>
  );
}

/**
 * Reference video → idea. The user pastes a TikTok / YouTube / FB / X / Threads / IG
 * link or uploads a file; the server breaks it down (frames + optional transcript)
 * and writes an idea. ``onUse({ prompt, reference, genre, plan })`` hands the idea
 * back: ``plan`` true means "create the project and plan the storyboard now".
 */
export default function VideoInspiration({ profileId, language, targetSeconds, onClose, onUse }) {
  const t = useT();
  const [source, setSource] = React.useState('link');
  const [url, setUrl] = React.useState('');
  const [file, setFile] = React.useState(null);
  const [hint, setHint] = React.useState('');
  const [task, setTask] = React.useState(null);
  const [error, setError] = React.useState('');
  const [starting, setStarting] = React.useState(false);
  const [idea, setIdea] = React.useState('');
  const [attach, setAttach] = React.useState(true);
  const alive = React.useRef(true);
  React.useEffect(() => () => { alive.current = false; }, []);
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const poll = React.useCallback((id) => {
    const tick = async () => {
      if (!alive.current) return;
      try {
        const next = await api.get(`/inspire/${id}`);
        if (!alive.current) return;
        setTask(next);
        if (next.status === 'done') {
          setIdea(next.result?.idea?.idea_prompt || '');
          return;
        }
        if (next.status === 'failed') {
          setError(next.error || t('insp.failed'));
          return;
        }
      } catch (err) {
        if (!alive.current) return;
        setError(err.message);
        setTask(null);
        return;
      }
      setTimeout(tick, POLL_MS);
    };
    setTimeout(tick, POLL_MS);
  }, [t]);

  async function start(e) {
    e?.preventDefault();
    setError('');
    if (source === 'link' && !url.trim()) return;
    if (source === 'file' && !file) return;
    if (file && source === 'file' && file.size > MAX_MB * 1024 * 1024) {
      setError(t('insp.tooBig', { mb: MAX_MB }));
      return;
    }
    const fd = new FormData();
    if (source === 'link') fd.append('url', url.trim());
    else fd.append('file', file);
    fd.append('hint', hint.trim());
    fd.append('language', language);
    fd.append('target_seconds', String(Number(targetSeconds) || 30));
    if (profileId) fd.append('profile_id', String(profileId));
    setStarting(true);
    try {
      const created = await api.form('/inspire', fd);
      if (!alive.current) return;
      setTask(created);
      poll(created.id);
    } catch (err) {
      if (alive.current) setError(err.message);
    } finally {
      if (alive.current) setStarting(false);
    }
  }

  function reset() {
    setTask(null);
    setError('');
    setIdea('');
  }

  const running = task && (task.status === 'queued' || task.status === 'running');
  const result = task?.status === 'done' ? task.result : null;
  const analysis = result?.analysis || {};
  const ideaMeta = result?.idea || {};

  function use(plan) {
    const prompt = idea.trim();
    if (!prompt) return;
    onUse({
      prompt,
      reference: attach ? (result?.reference || '') : '',
      title: ideaMeta.title || '',
      genre: ideaMeta.genre || 'auto',
      plan,
    });
  }

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && !running && onClose()}>
      <div className="modal wide" role="dialog" aria-modal="true" aria-labelledby="insp-title">
        <div className="row between" style={{ marginBottom: 6, flexWrap: 'nowrap', alignItems: 'flex-start' }}>
          <h2 id="insp-title" style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
            <Icon name="film" /> {t('insp.title')}
          </h2>
          <button type="button" className="btn ghost icon" onClick={onClose} aria-label={t('action.close')}><Icon name="x" /></button>
        </div>

        {!task && (
          <form className="stack" style={{ gap: 14 }} onSubmit={start}>
            <p className="muted small" style={{ margin: 0 }}>{t('insp.intro')}</p>
            <div className="chips">
              <button type="button" className={`chip${source === 'link' ? ' active' : ''}`} onClick={() => setSource('link')}>
                <Icon name="link" size={14} /> {t('insp.fromLink')}
              </button>
              <button type="button" className={`chip${source === 'file' ? ' active' : ''}`} onClick={() => setSource('file')}>
                <Icon name="upload" size={14} /> {t('insp.fromFile')}
              </button>
            </div>
            {source === 'link' ? (
              <label className="field">
                <span>{t('insp.linkLabel')} <span className="hint">{t('insp.linkHint')}</span></span>
                <input type="url" autoFocus value={url} placeholder="https://www.tiktok.com/@…/video/…"
                  onChange={(e) => setUrl(e.target.value)} />
              </label>
            ) : (
              <Dropzone accept="video/*,.mp4,.mov,.webm,.mkv,.m4v" onFile={setFile}>
                <div>{file ? <b>{file.name}</b> : t('insp.dropHint', { mb: MAX_MB })}</div>
              </Dropzone>
            )}
            <label className="field">
              <span>{t('insp.hintLabel')} <span className="hint">{t('insp.hintOptional')}</span></span>
              <textarea rows={2} value={hint} placeholder={t('insp.hintPlaceholder')} onChange={(e) => setHint(e.target.value)} />
            </label>
            <p className="faint small" style={{ margin: 0 }}>{t('insp.rights')}</p>
            {error && <div className="alert bad"><Icon name="alert" /><div>{error}</div></div>}
            <div className="actions" style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn ghost" onClick={onClose}>{t('action.cancel')}</button>
              <Button className="primary" icon="sparkles" type="submit" loading={starting}
                disabled={source === 'link' ? !url.trim() : !file}>{t('insp.analyze')}</Button>
            </div>
          </form>
        )}

        {running && (
          <div className="stack" style={{ gap: 12, padding: '12px 0' }}>
            <div className="row" style={{ gap: 8 }}><Icon name="loader" className="spin" /> {task.message || t('insp.working')}</div>
            <div className="insp-bar"><div style={{ width: `${Math.round((task.progress || 0) * 100)}%` }} /></div>
            <p className="faint small" style={{ margin: 0 }}>{t('insp.wait')}</p>
          </div>
        )}

        {task?.status === 'failed' && (
          <div className="stack" style={{ gap: 12 }}>
            <div className="alert bad"><Icon name="alert" /><div>{error || t('insp.failed')}</div></div>
            <div className="actions" style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn ghost" onClick={onClose}>{t('action.close')}</button>
              <Button icon="refresh" onClick={reset}>{t('insp.again')}</Button>
            </div>
          </div>
        )}

        {result && (
          <div className="stack" style={{ gap: 14 }}>
            {analysis.summary && <div className="alert info"><Icon name="info" /><div>{analysis.summary}</div></div>}
            <div className="insp-grid">
              {analysis.hook && <div><div className="opt-label">{t('insp.hook')}</div><div className="small">{analysis.hook}</div></div>}
              {analysis.pacing && <div><div className="opt-label">{t('insp.pacing')}</div><div className="small">{analysis.pacing}</div></div>}
              {analysis.camera && <div><div className="opt-label">{t('insp.camera')}</div><div className="small">{analysis.camera}</div></div>}
              {(analysis.lighting || analysis.palette) && (
                <div><div className="opt-label">{t('insp.look')}</div><div className="small">{[analysis.lighting, analysis.palette].filter(Boolean).join(' · ')}</div></div>
              )}
            </div>
            <List title={t('insp.why')} items={analysis.why_it_works} />
            {analysis.beats?.length > 0 && (
              <details>
                <summary className="small muted" style={{ cursor: 'pointer' }}>{t('insp.beats', { n: analysis.beats.length })}</summary>
                <ul className="insp-list">
                  {analysis.beats.map((b, i) => <li key={i}><b>{b.t}</b> {b.shows}{b.camera ? <span className="faint"> — {b.camera}</span> : null}</li>)}
                </ul>
              </details>
            )}
            <List title={t('insp.keep')} items={ideaMeta.keep} />
            <List title={t('insp.change')} items={ideaMeta.change} />
            <List title={t('insp.unverified')} items={ideaMeta.unverified} />
            {result.transcript_note && <p className="faint small" style={{ margin: 0 }}>{t('insp.noTranscript', { why: result.transcript_note })}</p>}
            <label className="field">
              <span>{t('insp.ideaLabel')} <span className="hint">{t('fixer.suggestedHint')}</span></span>
              <textarea rows={8} value={idea} onChange={(e) => setIdea(e.target.value)} />
            </label>
            <label className="row small" style={{ gap: 8, cursor: 'pointer' }}>
              <input type="checkbox" checked={attach} onChange={(e) => setAttach(e.target.checked)} style={{ width: 'auto' }} />
              {t('insp.attach')}
            </label>
            <div className="insp-actions">
              <Button icon="refresh" className="ghost" onClick={reset}>{t('insp.again')}</Button>
              <Button icon="edit" disabled={!idea.trim()} onClick={() => use(false)}>{t('insp.useIdea')}</Button>
              <Button className="primary" icon="sparkles" disabled={!idea.trim()} onClick={() => use(true)}>{t('insp.usePlan')}</Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
