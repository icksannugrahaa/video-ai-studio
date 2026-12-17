import React from 'react';
import { createPortal } from 'react-dom';
import Icon from '../Icon.jsx';
import { Button, Ring, StatusBadge, fmtDuration } from '../kit.jsx';
import { useT } from '../../i18n.jsx';

const fmtClock = (sec) => {
  const t = Math.max(0, Math.floor(sec));
  const h = Math.floor(t / 3600);
  const mm = String(Math.floor((t % 3600) / 60)).padStart(h ? 2 : 1, '0');
  return `${h ? `${h}:` : ''}${mm}:${String(t % 60).padStart(2, '0')}`;
};
import SceneTrack from './SceneTrack.jsx';
import { JOB_LABEL, RESUMABLE, isActive, jobPhases, overallProgress, sceneState } from './shared.js';

function useNow(active) {
  const [now, setNow] = React.useState(() => Date.now() / 1000);
  React.useEffect(() => {
    if (!active) return undefined;
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, [active]);
  return now;
}

/** True while ``ref``'s element is scrolled out of the viewport. */
function useOffscreen(ref, enabled) {
  const [off, setOff] = React.useState(false);
  React.useEffect(() => {
    const el = ref.current;
    if (!enabled || !el || typeof IntersectionObserver === 'undefined') { setOff(false); return undefined; }
    const io = new IntersectionObserver(([entry]) => setOff(!entry.isIntersecting), { threshold: 0.15 });
    io.observe(el);
    return () => io.disconnect();
  }, [ref, enabled]);
  return off;
}

/** Compact progress pill shown while the full job card is scrolled away. */
function FloatingJob({ job, pct, label, meta, elapsed, onShow, onCancel }) {
  const t = useT();
  return createPortal(
    <div className="job-float" role="status" aria-live="polite">
      <button className="job-float-main" onClick={onShow} title={t('job.viewDetail')}>
        <Ring value={pct} size={40} stroke={4} />
        <span className="grow" style={{ minWidth: 0 }}>
          <span className="row between" style={{ flexWrap: 'nowrap', gap: 8 }}>
            <b className="ellipsis">{label}</b>
            <span className="job-float-timer mono" title={t('job.elapsed')}><Icon name="clock" size={11} /> {fmtClock(elapsed)}</span>
          </span>
          <span className="faint small ellipsis" style={{ display: 'block' }}>{meta}</span>
        </span>
      </button>
      <button className="btn ghost icon sm" title={t('job.cancel')} onClick={onCancel}><Icon name="stop" size={14} /></button>
      <div className="job-float-bar"><div style={{ width: `${Math.max(2, pct * 100)}%` }} /></div>
    </div>,
    document.body,
  );
}

const PHASE_LABEL = {
  edit: 'job.phase.edit', clips: 'job.phase.clips', narration: 'job.phase.narration', join: 'job.phase.join', mix: 'job.phase.mix',
};

/** The job's steps in order, so it is clear what is done, what runs now and what is left. */
function Phases({ phases, failed, stopped, clipDetail }) {
  const t = useT();
  return (
    <ol className="job-phases">
      {phases.map((p, i) => {
        const state = p.state !== 'current' ? p.state : failed ? 'failed' : stopped ? 'stopped' : 'current';
        return (
          <li key={p.id} className={state}>
            <span className="num">
              {state === 'done' ? <Icon name="check" size={12} strokeWidth={3} />
                : state === 'failed' ? <Icon name="alert" size={12} />
                  : state === 'stopped' ? <Icon name="stop" size={10} />
                  : state === 'current' ? <Icon name="loader" size={12} className="spin" /> : i + 1}
            </span>
            <span className="label">{t(PHASE_LABEL[p.id])}</span>
            {p.id === 'clips' && clipDetail && <span className="detail mono">{clipDetail}</span>}
          </li>
        );
      })}
    </ol>
  );
}

/** Clip counts per state; a count opens the first scene in that state. */
function ClipCounts({ scenes, onSelectScene }) {
  const t = useT();
  const counts = { done: 0, running: 0, failed: 0, stale: 0, pending: 0 };
  const first = {};
  scenes.forEach((s, i) => {
    const st = sceneState(s);
    counts[st] += 1;
    if (first[st] == null) first[st] = i;
  });
  const items = [
    ['done', 'sb.stateDone'], ['running', 'sb.stateRunning'], ['failed', 'sb.stateFailed'],
    ['stale', 'sb.stateStale'], ['pending', 'sb.statePending'],
  ].filter(([k]) => counts[k] > 0 || k === 'done');
  return (
    <div className="clip-counts">
      {items.map(([k, label]) => (
        <button key={k} type="button" className={`clip-count ${k}`} disabled={first[k] == null}
          onClick={() => first[k] != null && onSelectScene?.(first[k])} title={t(label)}>
          <i /> <b>{counts[k]}</b> <span>{t(label)}</span>
        </button>
      ))}
    </div>
  );
}

export default function JobCard({ job, scenes, song = false, onCancel, onResume, onSelectScene, onPreview, previewJob }) {
  const t = useT();
  const cardRef = React.useRef(null);
  const active = isActive(job);
  const now = useNow(active);
  const offscreen = useOffscreen(cardRef, active);
  // Pace is measured from when this page first saw the job, so a resumed job
  // (that starts at, say, 60%) does not get an absurdly short estimate.
  const seen = React.useRef(null);
  if (job && job.status === 'running' && seen.current?.id !== job.id) {
    seen.current = { id: job.id, t: Date.now() / 1000, p: job.progress || 0 };
  }
  if (!job) return null;
  const done = scenes.filter((s) => sceneState(s) === 'done').length;
  const running = scenes.filter((s) => sceneState(s) === 'running').length;
  const pct = overallProgress(job, done, scenes.length);
  const elapsed = Math.max(0, now - job.created_at);
  const base = seen.current?.id === job.id ? seen.current : null;
  const raw = job.progress || 0;
  const rate = base && now - base.t > 30 && raw - base.p > 0.01 ? (raw - base.p) / (now - base.t) : 0;
  // Clip-based estimate (average generation time of finished clips) beats the
  // progress-rate estimate while clips are still being generated.
  const timed = scenes.filter((s) => sceneState(s) === 'done' && s.clip_gen_seconds != null);
  const avgClip = timed.length ? timed.reduce((t, s) => t + s.clip_gen_seconds, 0) / timed.length : 0;
  const clipEta = avgClip && ['render', 'edit', 'regenerate'].includes(job.kind) && done < scenes.length
    ? (scenes.length - done) * avgClip : null;
  const eta = active && job.status === 'running' ? (clipEta || (rate ? (1 - raw) / rate : null)) : null;
  const failed = job.status === 'failed';
  const showDots = scenes.length > 0 && ['render', 'edit', 'regenerate'].includes(job.kind);
  const phases = jobPhases(job, { song });
  const clipDetail = showDots ? `${done}/${scenes.length}` : null;
  const startedAt = new Date(job.created_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

  const floatMeta = [
    job.status === 'queued' ? (job.queue_ahead ? t('job.queuedAhead', { n: job.queue_ahead }) : t('job.queued')) : null,
    showDots ? t('job.clipCount', { done, total: scenes.length }) : null,
    eta ? t('job.etaLeft', { dur: fmtDuration(eta, t) }) : null,
    !showDots && job.message ? job.message : null,
  ].filter(Boolean).join(' · ') || job.message || t('job.processing');

  return (
    <>
    {active && offscreen && (
      <FloatingJob job={job} pct={pct} label={t(JOB_LABEL[job.kind]) || job.kind} meta={floatMeta} elapsed={elapsed}
        onShow={() => cardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })} onCancel={onCancel} />
    )}
    <div ref={cardRef} className={`card job${active ? ' active' : ''}${failed ? ' failed' : ''}`} role="status" aria-live="polite">
      <div className="job-top">
        {active ? <Ring value={pct} /> : (
          <div className="ring" style={{ width: 52, height: 52, display: 'grid', placeItems: 'center', borderRadius: '50%', background: failed ? 'var(--bad-soft)' : job.status === 'succeeded' ? 'var(--ok-soft)' : 'var(--surface-3)', color: failed ? 'var(--bad)' : job.status === 'succeeded' ? 'var(--ok)' : 'var(--muted)' }}>
            <Icon name={failed ? 'alert' : job.status === 'succeeded' ? 'check' : 'stop'} size={22} />
          </div>
        )}
        <div className="grow stack tight">
          <div className="row between">
            <strong>{t(JOB_LABEL[job.kind]) || job.kind}</strong>
            <StatusBadge status={job.status} />
          </div>
          <div className="job-meta">
            {showDots && <span><Icon name="film" size={12} /> {t('job.clipCount', { done, total: scenes.length })}</span>}
            {running > 1 && active && <span>{t('job.parallel', { n: running })}</span>}
            {active && <span title={t('job.startedAt', { time: startedAt })}><Icon name="clock" size={12} /> {fmtDuration(elapsed, t)}</span>}
            {eta && <span>{t('job.etaLeft', { dur: fmtDuration(eta, t) })}</span>}
          </div>
        </div>
      </div>
      {active && <div className="progress striped" style={{ margin: '14px 0 12px' }}><div style={{ width: `${Math.max(2, pct * 100)}%` }} /></div>}
      {phases.length > 1 && (
        <div style={{ marginTop: active ? 0 : 14 }}>
          <Phases phases={phases} failed={failed} stopped={!active} clipDetail={clipDetail} />
        </div>
      )}
      <div className={`job-now${failed ? ' failed' : ''}`} style={{ marginTop: active || phases.length > 1 ? 0 : 12 }}>
        <span className="job-now-label">{t(failed ? 'job.stoppedAt' : active ? 'job.now' : 'job.lastStep')}</span>
        <span className="job-msg" title={job.message || undefined}>
          {job.status === 'queued' && job.queue_ahead
            ? t('job.queuedMsg', { n: job.queue_ahead })
            : job.message || (active ? t('job.starting') : '—')}
        </span>
      </div>
      {showDots && (active || failed) && (
        <>
          <ClipCounts scenes={scenes} onSelectScene={onSelectScene} />
          <SceneTrack scenes={scenes} compact onPick={(i) => onSelectScene?.(i)} />
        </>
      )}
      <div className="row" style={{ marginTop: 14 }}>
        {active && onPreview && ['render', 'edit', 'regenerate'].includes(job.kind) && (
          <Button className="sm" icon="eye" loading={isActive(previewJob)} onClick={onPreview}
            title={t('job.previewTitle')}>
            {isActive(previewJob)
              ? t('job.previewBusy', { pct: Math.round((previewJob.progress || 0) * 100) })
              : t('job.previewCta', { n: done })}
          </Button>
        )}
        {active && <Button className="danger sm" icon="stop" onClick={onCancel}>{t('job.cancel')}</Button>}
        {!active && onResume && RESUMABLE.includes(job.kind) && ['failed', 'canceled'].includes(job.status) && (
          <>
            <Button className="primary" icon="play" onClick={onResume}>{t('job.resume')}</Button>
            <span className="faint small">{t('job.resumeHint')}</span>
          </>
        )}
      </div>
    </div>
    </>
  );
}
