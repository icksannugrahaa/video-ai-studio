import React from 'react';
import Icon from '../Icon.jsx';
import { Button, CopyButton } from '../kit.jsx';
import { useT } from '../../i18n.jsx';

// Step-by-step guide shown while a rebuild runs, so it is clear what happens now, what the user has
// to do next and how far the storyboard is. ``guide``: { newSong, backup, after } where ``after`` is
// the id of the newest job when the rebuild started (a plan job after it belongs to this rebuild).
// ``writing``: the rebuild request is still running, so the project still shows the old scenes and song.
export default function RebuildGuide({ project, guide, writing, activeJob, onTab, onPlan, onMakeSong, onRender,
  onCancelJob, onClose }) {
  const t = useT();
  const [made, setMade] = React.useState(false);  // the user says the song is made: on to the upload
  const o = project.options;
  const target = project.target_seconds;
  const hasScenes = project.scenes.length > 0;
  const planJob = activeJob && activeJob.kind === 'plan' ? activeJob : null;
  // auto mode: the router's music model makes the song, then the storyboard follows by itself
  const auto = guide.newSong && o.music_mode === 'generate';
  const songJob = activeJob && activeJob.kind === 'music' ? activeJob : null;
  const lastSong = project.jobs.find((j) => j.kind === 'music' && j.id > (guide.after || 0));
  const songFailed = !writing && !songJob && !o.music_file && lastSong && ['failed', 'canceled'].includes(lastSong.status);
  const lastPlan = project.jobs.find((j) => j.kind === 'plan' && j.id > (guide.after || 0));
  const planFailed = !writing && !planJob && !hasScenes && lastPlan && ['failed', 'canceled'].includes(lastPlan.status);
  const planned = !writing && hasScenes && !planJob;

  const clearLabel = guide.backup ? t('rebuild.clearBackup') : t('rebuild.clear');
  const planStep = {
    key: 'plan',
    label: guide.newSong ? t('rebuild.planSong') : t('rebuild.plan'),
    done: planned,
    failed: planFailed,
    body: planJob ? (
      <>
        <div className="progress striped" style={{ margin: '8px 0 6px' }}>
          <div style={{ width: `${Math.max(3, (planJob.progress || 0) * 100)}%` }} />
        </div>
        <div className="faint small row" style={{ justifyContent: 'space-between' }}>
          <span>{planJob.message || t('rebuild.planWaiting')} · {Math.round((planJob.progress || 0) * 100)}%</span>
          <Button className="sm ghost" icon="x" onClick={onCancelJob}>{t('action.cancel')}</Button>
        </div>
      </>
    ) : planFailed ? (
      <>
        <p className="small" style={{ margin: '4px 0 8px' }}>{lastPlan.message || t('rebuild.planFailed')}</p>
        <Button className="sm primary" icon="sparkles" onClick={onPlan}>{t('rebuild.planRetry')}</Button>
      </>
    ) : !planned ? (
      <p className="faint small" style={{ margin: '4px 0 0' }}><Icon name="loader" className="spin" size={13} /> {t('rebuild.planWaiting')}</p>
    ) : null,
  };
  const checkStep = {
    key: 'check',
    label: t('rebuild.check'),
    done: false,
    body: planned ? (
      <>
        <p className="small" style={{ margin: '4px 0 8px' }}>{t('rebuild.checkText', { n: project.scenes.length })}</p>
        <div className="row">
          <Button className="sm primary" icon="play" onClick={onRender}>{t('rebuild.render')}</Button>
          <Button className="sm" icon="layers" onClick={() => { onTab('storyboard'); onClose(); }}>{t('rebuild.close')}</Button>
        </div>
      </>
    ) : null,
  };
  const autoStep = {
    key: 'auto',
    label: t('rebuild.autoSong', { model: project.music_model || '—' }),
    done: !writing && Boolean(o.music_file),
    failed: songFailed,
    body: songJob ? (
      <>
        <div className="progress striped" style={{ margin: '8px 0 6px' }}>
          <div style={{ width: `${Math.max(3, (songJob.progress || 0) * 100)}%` }} />
        </div>
        <div className="faint small row" style={{ justifyContent: 'space-between' }}>
          <span>{songJob.message || t('rebuild.autoWaiting')} · {Math.round((songJob.progress || 0) * 100)}%</span>
          <Button className="sm ghost" icon="x" onClick={onCancelJob}>{t('rebuild.autoStop')}</Button>
        </div>
      </>
    ) : songFailed ? (
      <>
        <p className="small" style={{ margin: '4px 0 8px' }}>{lastSong.message || t('rebuild.autoFailed')}</p>
        <div className="row">
          <Button className="sm primary" icon="sparkles" onClick={onMakeSong}>{t('rebuild.autoRetry')}</Button>
          <Button className="sm" icon="music" onClick={() => onTab('music')}>{t('rebuild.autoManual')}</Button>
        </div>
      </>
    ) : (
      <p className="faint small" style={{ margin: '4px 0 0' }}><Icon name="loader" className="spin" size={13} /> {t('rebuild.autoWaiting')}</p>
    ),
  };
  const steps = auto ? [
    {
      key: 'lyrics',
      label: t('rebuild.lyrics', { s: target }),
      done: !writing && Boolean(o.lyrics),
      body: writing ? <p className="faint small" style={{ margin: '4px 0 0' }}><Icon name="loader" className="spin" size={13} /> {t('rebuild.lyricsWriting')}</p>
        : <p className="faint small" style={{ margin: '4px 0 0' }}>{clearLabel}</p>,
    },
    autoStep,
    planStep,
    checkStep,
  ] : guide.newSong ? [
    {
      key: 'lyrics',
      label: t('rebuild.lyrics', { s: target }),
      done: !writing && Boolean(o.lyrics),
      body: writing ? <p className="faint small" style={{ margin: '4px 0 0' }}><Icon name="loader" className="spin" size={13} /> {t('rebuild.lyricsWriting')}</p>
        : <p className="faint small" style={{ margin: '4px 0 0' }}>{clearLabel}</p>,
    },
    {
      key: 'make',
      label: t('rebuild.makeSong'),
      done: !writing && (made || Boolean(o.music_file)),
      body: !writing && o.music_prompt ? (
        <>
          <p className="small" style={{ margin: '4px 0 8px' }}>{t('rebuild.makeSongText', { s: target })}</p>
          <div className="row">
            <CopyButton text={o.music_prompt} label={t('rebuild.copyPrompt')} />
            <Button className="sm primary" icon="check" onClick={() => setMade(true)}>{t('rebuild.songMade')}</Button>
          </div>
        </>
      ) : null,
    },
    {
      key: 'upload',
      label: t('rebuild.upload'),
      done: !writing && Boolean(o.music_file),
      body: !writing && o.music_prompt && !o.music_file ? (
        <>
          <p className="small" style={{ margin: '4px 0 8px' }}>{t('rebuild.uploadText')}</p>
          <div className="row">
            <Button className="sm primary" icon="music" onClick={() => onTab('music')}>{t('rebuild.openMusic')}</Button>
            <Button className="sm ghost" onClick={() => setMade(false)}>{t('rebuild.backToPrompt')}</Button>
          </div>
        </>
      ) : null,
    },
    planStep,
    checkStep,
  ] : [
    { key: 'clear', label: clearLabel, done: !writing },
    planStep,
    checkStep,
  ];
  const current = steps.findIndex((s) => !s.done);
  const doneCount = steps.filter((s) => s.done).length;
  return (
    <div className="card rebuild-guide">
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'baseline' }}>
        <h3><Icon name="sparkles" /> {t('rebuild.title')}</h3>
        <span className="row faint small" style={{ gap: 6 }}>
          {t('rebuild.stepOf', { n: Math.min(current + 1, steps.length), total: steps.length })}
          <button type="button" className="btn ghost icon" title={t('rebuild.hide')} aria-label={t('rebuild.hide')}
            onClick={onClose}><Icon name="x" size={14} /></button>
        </span>
      </div>
      <div className="progress" style={{ margin: '8px 0 14px' }}><div style={{ width: `${(doneCount / steps.length) * 100}%` }} /></div>
      <ol className="rebuild-steps">
        {steps.map((s, i) => {
          const state = s.failed ? 'failed' : s.done ? 'done' : i === current ? 'current' : 'todo';
          return (
            <li key={s.key} className={state}>
              <span className="num">
                {state === 'done' ? <Icon name="check" size={13} strokeWidth={3} />
                  : state === 'failed' ? <Icon name="alert" size={13} /> : i + 1}
              </span>
              <div>
                <strong>{s.label}</strong>
                {(state === 'current' || state === 'failed') && s.body}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
