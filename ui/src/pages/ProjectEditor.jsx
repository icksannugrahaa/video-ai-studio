import React from 'react';
import { api, fileUrl } from '../api.js';
import Icon from '../components/Icon.jsx';
import { Button, Empty, StatusBadge, Switch, fmtDuration, useDialog, useToast } from '../components/kit.jsx';
import { isPromptReviewed, markPromptReviewed, reviewAndConfirmPrompt } from '../components/PromptFixer.jsx';
import JobCard from '../components/editor/JobCard.jsx';
import MusicPanel from '../components/editor/MusicPanel.jsx';
import Player from '../components/editor/Player.jsx';
import SettingsPanel from '../components/editor/SettingsPanel.jsx';
import Storyboard, { promptBudget } from '../components/editor/Storyboard.jsx';
import SeriesCard from '../components/editor/SeriesCard.jsx';
import SummaryCard from '../components/editor/SummaryCard.jsx';
import BackupsCard from '../components/editor/BackupsCard.jsx';
import RebuildGuide from '../components/editor/RebuildGuide.jsx';
import { isActive, sceneState, totalSeconds } from '../components/editor/shared.js';
import { useT } from '../i18n.jsx';
import { alertHidden, askNotifyPermission, pickNotice } from '../components/editor/notify.js';

const EDIT_EXAMPLES = ['editor.ex1', 'editor.ex2', 'editor.ex3', 'editor.ex4'];

function Stepper({ steps }) {
  const current = steps.findIndex((s) => !s.done);
  return (
    <div className="stepper">
      {steps.map((s, i) => (
        <div key={s.label} className={`step${s.done ? ' done' : ''}${i === current ? ' current' : ''}`}>
          <span className="num">{s.done ? <Icon name="check" size={14} strokeWidth={3} /> : i + 1}</span>
          <span style={{ whiteSpace: 'nowrap' }}>{s.label}</span>
          <span className="line" />
        </div>
      ))}
    </div>
  );
}

const songMode = (o) => o.music_mode === 'external' && o.music_style === 'song';
const autoSong = (o) => o.music_mode === 'generate' && o.music_style === 'song';
function NextStep({ project, clipsReady, onTab, onPlan, onMakeSong, onRender, onResume, onPreview, previewBusy, checkingPrompt, onRecompose }) {
  const t = useT();
  const total = project.scenes.length;
  const o = project.options;
  const hasFinal = project.files.includes('final.mp4');
  let icon = 'sparkles';
  let title;
  let text;
  let actions;
  if (!project.profile_id) {
    icon = 'server';
    title = t('next.pickProfileTitle');
    text = t('next.pickProfileText');
    actions = <Button className="primary" icon="sliders" onClick={() => onTab('settings')}>{t('next.openSettings')}</Button>;
  } else if (!total && autoSong(o) && !o.music_file) {
    icon = 'music';
    title = t('next.autoSongTitle');
    text = t('next.autoSongText', { model: project.music_model || '—' });
    actions = (
      <>
        <Button className="primary" icon="sparkles" loading={checkingPrompt} disabled={!project.music_model} onClick={onMakeSong}>
          {checkingPrompt ? t('fixer.checking') : t('music.autoGo')}
        </Button>
        <Button icon="music" onClick={() => onTab('music')}>{t('next.openMusic')}</Button>
      </>
    );
  } else if (!total && songMode(o) && !o.lyrics) {
    icon = 'mic';
    title = t('next.songLyricsTitle');
    text = t('next.songLyricsText');
    actions = <Button className="primary" icon="music" onClick={() => onTab('music')}>{t('next.openMusic')}</Button>;
  } else if (!total && songMode(o) && !o.music_file) {
    icon = 'music';
    title = t('next.songUploadTitle');
    text = t('next.songUploadText');
    actions = (
      <>
        <Button className="primary" icon="music" onClick={() => onTab('music')}>{t('next.openMusic')}</Button>
        <Button icon="sparkles" loading={checkingPrompt} onClick={onPlan}>{checkingPrompt ? t('fixer.checking') : t('next.planWithoutSong')}</Button>
      </>
    );
  } else if (!total && songMode(o)) {
    title = t('next.songPlanTitle');
    text = t('next.songPlanText');
    actions = <Button className="primary" icon="sparkles" loading={checkingPrompt} onClick={onPlan}>{checkingPrompt ? t('fixer.checking') : t('next.songPlanCta')}</Button>;
  } else if (!total) {
    title = t('next.planTitle');
    text = t('next.planText');
    actions = <Button className="primary" icon="sparkles" loading={checkingPrompt} onClick={onPlan}>{checkingPrompt ? t('fixer.checking') : t('next.planCta')}</Button>;
  } else if (clipsReady === 0) {
    icon = 'play';
    title = t('next.renderTitle');
    text = t('next.renderText', { scenes: total, duration: fmtDuration(totalSeconds(project.scenes), t) });
    actions = <Button className="primary" icon="play" onClick={onRender}>{t('next.renderCta')}</Button>;
  } else if (clipsReady < total) {
    icon = 'play';
    title = t('next.partialTitle', { ready: clipsReady, total });
    text = t('next.partialText');
    actions = (
      <>
        <Button className="primary" icon="play" onClick={onResume}>{t('next.resumeCta')}</Button>
        <Button icon="eye" loading={previewBusy} onClick={onPreview}>{previewBusy ? t('next.previewBusy') : t('next.previewCta')}</Button>
      </>
    );
  } else if (!hasFinal) {
    icon = 'layers';
    title = t('next.allClipsTitle');
    text = t('next.allClipsText');
    actions = <Button className="primary" icon="layers" onClick={onResume}>{t('next.composeCta')}</Button>;
  } else if (o.music_mode === 'external' && !o.music_file) {
    icon = 'music';
    title = t('next.musicTitle');
    text = t('next.musicText');
    actions = <Button className="primary" icon="music" onClick={() => onTab('music')}>{t('next.openMusic')}</Button>;
  } else {
    icon = 'check';
    title = t('next.doneTitle');
    text = t('next.doneText');
    actions = (
      <>
        <a className="btn primary" href={fileUrl(project.id, 'final.mp4', project.updated_at)} download><Icon name="download" /> {t('next.download')}</a>
        <Button icon="layers" title={t('music.recomposeHint')} onClick={onRecompose}>{t('music.recompose')}</Button>
      </>
    );
  }
  return (
    <div className="card next-cta">
      <h3><Icon name={icon} /> {title}</h3>
      <p>{text}</p>
      <div className="row">{actions}</div>
    </div>
  );
}

// The two rebuild choices of a song project. ``picked`` is read by the caller after the dialog
// closes, so each switch writes into it as well as into its own state.
function RebuildOptions({ picked, target }) {
  const t = useT();
  const [backup, setBackup] = React.useState(picked.backup);
  const [newSong, setNewSong] = React.useState(picked.newSong);
  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <p style={{ margin: 0 }}>{t(newSong ? 'editor.replanBodyNewSong' : 'editor.replanBody')}</p>
      <Switch checked={backup} onChange={(v) => { picked.backup = v; setBackup(v); }}
        label={t('editor.replanBackupOpt')} hint={t('editor.replanBackupHint')} />
      <Switch checked={newSong} onChange={(v) => { picked.newSong = v; setNewSong(v); }}
        label={t('editor.replanNewSongOpt', { s: target })} hint={t('editor.replanNewSongHint')} />
    </div>
  );
}

export default function ProjectEditor({ projectId }) {
  const t = useT();
  const toast = useToast();
  const dialog = useDialog();
  const [project, setProject] = React.useState(null);
  const [backupsVersion, setBackupsVersion] = React.useState(0);
  const [loadError, setLoadError] = React.useState('');
  const [profiles, setProfiles] = React.useState([]);
  const [presets, setPresets] = React.useState([]);
  const [genres, setGenres] = React.useState([]);
  const [scenes, setScenes] = React.useState([]);
  const [dirty, setDirty] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [checkingPrompt, setCheckingPrompt] = React.useState(false);
  const checkingRef = React.useRef(false);
  const [tab, setTab] = React.useState('storyboard');
  const guideKey = `rebuild-guide-${projectId}`;
  const [guide, setGuideState] = React.useState(() => {
    try { return JSON.parse(sessionStorage.getItem(guideKey) || 'null'); } catch { return null; }
  });
  const [writing, setWriting] = React.useState(false);
  const setGuide = (g) => {
    setGuideState(g);
    if (g) sessionStorage.setItem(guideKey, JSON.stringify(g)); else sessionStorage.removeItem(guideKey);
  };
  const [selected, setSelected] = React.useState(null);
  const [source, setSource] = React.useState(null);
  const [title, setTitle] = React.useState('');
  const [instruction, setInstruction] = React.useState('');

  const dirtyRef = React.useRef(dirty);
  dirtyRef.current = dirty;
  const apply = React.useCallback((data) => {
    setProject(data);
    if (!dirtyRef.current) setScenes(data.scenes.map((s) => ({ ...s })));
  }, []);
  const load = React.useCallback(() => api.get(`/projects/${projectId}`).then(apply)
    .catch((e) => setLoadError(e.message)), [projectId, apply]);

  React.useEffect(() => {
    load();
    api.get('/profiles').then(setProfiles).catch(() => {});
    api.get('/presets').then(setPresets).catch(() => {});
    api.get('/genres').then(setGenres).catch(() => {});
  }, [load]);
  React.useEffect(() => { if (project) setTitle(project.title); }, [project?.title]); // eslint-disable-line react-hooks/exhaustive-deps

  const active = project?.active_job;
  const previewJob = project?.preview_job;
  const previewBusy = isActive(previewJob);
  // Always poll: fast while a job runs, slow otherwise so jobs started elsewhere show up.
  React.useEffect(() => {
    // A running job keeps polling in a hidden tab, or nobody could be told it finished.
    const timer = setInterval(() => { if (!document.hidden || active || previewBusy) load(); }, active || previewBusy ? 3000 : 15000);
    return () => clearInterval(timer);
  }, [active?.id, previewBusy, load]); // eslint-disable-line react-hooks/exhaustive-deps

  // "Render sementara" finished (or failed) → show it / say why.
  const prevPreview = React.useRef(null);
  React.useEffect(() => {
    const prev = prevPreview.current;
    if (prev && previewJob && prev.id === previewJob.id && isActive(prev) && !isActive(previewJob)) {
      if (previewJob.status === 'succeeded') {
        setSource('preview');
        toast(t('editor.previewReady', { n: (previewJob.result?.scenes_used || []).length }), 'ok');
      } else if (previewJob.status === 'failed') {
        toast(t('editor.previewFailed', { msg: previewJob.message }), 'bad');
      }
    }
    prevPreview.current = previewJob || null;
  }, [previewJob?.id, previewJob?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  // Final video appeared → show it.
  const hasFinal = project?.files.includes('final.mp4');
  const prevFinal = React.useRef(hasFinal);
  React.useEffect(() => {
    if (hasFinal && prevFinal.current === false) setSource('final');
    prevFinal.current = hasFinal;
  }, [hasFinal]);

  // Storyboard / clips / final video ready, or the job failed → tell the user.
  const seen = React.useRef(null);
  React.useEffect(() => {
    if (!project) return;
    const notice = pickNotice(seen.current, project);
    if (notice) {
      const message = t(notice.key);
      toast(notice.msg ? `${message} ${notice.msg}` : message, notice.tone);
      alertHidden(project.title || t('notify.appName'), notice.msg ? `${message} ${notice.msg}` : message);
    }
    seen.current = { jobId: project.active_job?.id, ready: project.clips_ready, total: project.scenes.length };
  }, [project]); // eslint-disable-line react-hooks/exhaustive-deps

  // Unsaved storyboard: warn before leaving, Ctrl/Cmd+S to save.
  const saveRef = React.useRef(null);
  React.useEffect(() => {
    const onBeforeUnload = (e) => { if (dirtyRef.current) { e.preventDefault(); e.returnValue = ''; } };
    const onKey = (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's' && dirtyRef.current) { e.preventDefault(); saveRef.current?.(); }
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('beforeunload', onBeforeUnload); window.removeEventListener('keydown', onKey); };
  }, []);

  if (!project) {
    return loadError
      ? <div className="card"><Empty icon="alert" title={t('editor.loadError')}>{loadError}<a href="#/projects">{t('editor.backToProjects')}</a></Empty></div>
      : <Empty icon="loader" title={t('editor.loadingProject')} />;
  }

  const busy = isActive(active);
  const lastJob = active || project.jobs[0];
  const clipsReady = project.clips_ready ?? project.scenes.filter((s) => sceneState(s) === 'done').length;
  const o = project.options;

  async function run(fn, okMessage) {
    try {
      const result = await fn();
      if (okMessage) toast(okMessage, 'ok');
      await load();
      return result;
    } catch (err) {
      toast(err.message, 'bad');
      return null;
    }
  }

  const setOption = (key, value) => setProject((p) => ({ ...p, options: { ...p.options, [key]: value } }));

  function saveTitle() {
    if (title.trim() === project.title) return;
    run(() => api.patch(`/projects/${projectId}`, { title: title.trim() }), t('editor.titleSaved'));
  }

  async function saveScenes() {
    const bad = scenes.findIndex((s) => !s.visual_prompt.trim() || !(Number(s.duration) >= 1 && Number(s.duration) <= 30));
    if (bad >= 0) {
      setSelected(bad);
      toast(t('editor.sceneInvalid', { n: bad + 1 }), 'bad');
      return;
    }
    const tooLong = scenes.findIndex((s) => promptBudget(s, project.prompt_limit)?.level === 'bad');
    if (tooLong >= 0) {
      setSelected(tooLong);
      toast(t('editor.scenePromptTooLong', { n: tooLong + 1, max: project.prompt_limit }), 'bad');
      return;
    }
    // The server matches scenes by position: a changed visual/duration at an index throws away that clip.
    const old = project.scenes;
    const lost = old.filter((s, i) => sceneState(s) === 'done' && (!scenes[i]
      || scenes[i].visual_prompt !== s.visual_prompt || Math.abs(Number(scenes[i].duration) - Number(s.duration)) > 0.01
      || Boolean(scenes[i].continues && i > 0) !== Boolean(s.continues)
      || (scenes[i].location || '') !== (s.location || ''))).length;
    if (lost && !(await dialog.confirm({
      title: t('editor.saveStoryboardTitle'),
      body: <>{t('editor.saveStoryboardBody', { n: lost })}</>,
      confirmLabel: t('editor.saveStoryboardConfirm'),
    }))) return;
    setSaving(true);
    const body = { scenes: scenes.map((s, i) => ({ visual_prompt: s.visual_prompt, narration: s.narration || '',
      duration: Number(s.duration), continues: i > 0 && Boolean(s.continues), location: (s.location || '').trim() })) };
    const result = await run(() => api.put(`/projects/${projectId}/scenes`, body));
    setSaving(false);
    if (result) {
      setDirty(false);
      setScenes(result.scenes.map((s) => ({ ...s })));
      toast(t('editor.storyboardSaved', { n: result.diff.changed_visual.length }), 'ok');
    }
  }
  saveRef.current = saveScenes;

  function startPreview() {
    return run(() => api.post(`/projects/${projectId}/preview`),
      busy ? t('editor.previewStartedBusy') : t('editor.previewStarted'));
  }

  function resetScenes() {
    setDirty(false);
    setScenes(project.scenes.map((s) => ({ ...s })));
  }

  function musicWarning() {
    if (o.music_mode !== 'external' || o.music_file) return null;
    return o.music_style === 'song' ? t('editor.musicWarningSong') : t('editor.musicWarningNone');
  }

  async function startRender(resume) {
    if (dirty) { toast(t('editor.saveFirst'), 'bad'); return; }
    askNotifyPermission();
    let estimate;
    try {
      ({ estimate } = await api.post(`/projects/${projectId}/render`, {}));
    } catch (e) { toast(e.message, 'bad'); return; }
    const warn = musicWarning();
    const first = estimate.pending_idx?.[0];
    const ok = await dialog.confirm({
      title: resume ? t('editor.resumeRenderTitle') : t('editor.startRenderTitle'),
      body: (
        <>
          <div className="stats">
            <div className="stat"><b>{estimate.clips_to_generate}</b><span>{t('editor.newClips')}</span></div>
            <div className="stat"><b>{estimate.scenes - estimate.clips_to_generate}</b><span>{t('editor.reusedClips')}</span></div>
            <div className="stat"><b>{fmtDuration(estimate.total_seconds, t)}</b><span>{t('editor.videoDuration')}</span></div>
          </div>
          {estimate.clips_to_generate
            ? <>{t('editor.startFromScene', { n: first + 1 })}</>
            : t('editor.allClipsExist')}
          {estimate.redo_idx?.length > 0 && (
            <div className="alert warn" style={{ marginTop: 12 }}><Icon name="refresh" />
              <div>{t('editor.redoWrong', { list: estimate.redo_idx.map((i) => i + 1).join(', ') })}</div></div>
          )}
          {warn && <div className="alert warn" style={{ marginTop: 12 }}><Icon name="alert" /><div>{warn}</div></div>}
        </>
      ),
      confirmLabel: estimate.clips_to_generate ? t('editor.renderNClips', { n: estimate.clips_to_generate }) : t('editor.composeBtn'),
    });
    if (!ok) return;
    await run(() => api.post(`/projects/${projectId}/render`, { confirm: true }), resume ? t('editor.renderResumed') : t('editor.renderStarted'));
  }

  async function ensurePromptReviewed() {
    const trimmed = (project.prompt || '').trim();
    if (!trimmed || !project.profile_id || isPromptReviewed(project.id, trimmed)) return true;
    if (checkingRef.current) return false;
    checkingRef.current = true;
    setCheckingPrompt(true);
    try {
      const res = await reviewAndConfirmPrompt({
        prompt: project.prompt,
        genre: o.genre || 'auto',
        preset: project.preset,
        target_seconds: project.target_seconds,
        language: project.language,
        profile_id: project.profile_id,
        dialog,
        toast,
        t,
        mode: 'beforeStart',
      });
      if (res.action === 'cancel') return false;
      if (res.action === 'apply' && res.prompt.trim() !== trimmed) {
        const updated = await run(() => api.patch(`/projects/${projectId}`, { prompt: res.prompt }), t('fixer.applied'));
        if (!updated) return false;
      }
      if (res.reviewed) markPromptReviewed(project.id, res.prompt);
      return true;
    } finally {
      checkingRef.current = false;
      setCheckingPrompt(false);
    }
  }

  async function startMakeSong() {
    if (!(await ensurePromptReviewed())) return;
    await run(() => api.post(`/projects/${projectId}/music-generate`), t('music.autoStarted', { model: project.music_model }));
  }

  async function plan() {
    askNotifyPermission();
    if (!(await ensurePromptReviewed())) return;
    if (!project.scenes.length) {
      const res = await run(() => api.post(`/projects/${projectId}/plan`));
      if (res) {
        if (res.music_started || res.kind === 'music') {
          toast(t('editor.buildAllSongStarted', { model: project.music_model }), 'ok');
        } else if (o.music_mode === 'generate' && !o.music_file && project.music_model) {
          toast(t('editor.buildAllMusicStarted', { model: project.music_model }), 'ok');
        } else {
          toast(t('editor.planStarted'), 'ok');
        }
      }
      return;
    }
    if (o.music_style === 'song') {
      await rebuildSong();
      return;
    }
    // Rebuild starts from scratch; the current result can be kept as a backup first.
    const choice = await dialog.choose({
      title: t('editor.replanTitle'),
      body: t('editor.replanBody'),
      choices: [
        { value: 'clear', label: t('editor.replanNoBackup'), danger: true },
        { value: 'backup', label: t('editor.replanWithBackup'), primary: true },
      ],
    });
    if (!choice) return;
    setGuide({ newSong: false, backup: choice === 'backup', after: project.jobs[0]?.id || 0 });
    setWriting(true);
    const done = await run(() => api.post(`/projects/${projectId}/plan`, { reset: true, backup: choice === 'backup' }),
      t(choice === 'backup' ? 'editor.replanBackedUp' : 'editor.planStarted'));
    setWriting(false);
    if (!done) setGuide(null);
    setBackupsVersion((v) => v + 1);
  }

  // Song mode: whether to back up and whether to start over with new lyrics and a new song are
  // two separate choices. A song far from the target is kept by a plain rebuild (the video
  // follows the song), so a new song is pre-selected then.
  async function rebuildSong() {
    const off = project.song_off_target ? Math.round(project.song_seconds) : null;
    const picked = { backup: true, newSong: off != null };
    const ok = await dialog.confirm({
      title: t('editor.replanTitle'),
      body: (
        <>
          {off != null && (
            <div className="alert warn" style={{ marginBottom: 12 }}><Icon name="alert" />
              <div>{t('editor.songOffTarget', { song: off, target: project.target_seconds })}</div></div>
          )}
          <RebuildOptions picked={picked} target={project.target_seconds} />
        </>
      ),
      confirmLabel: t('editor.replan'),
    });
    if (!ok) return;
    const body = { reset: true, backup: picked.backup, rewrite_song: picked.newSong };
    const after = project.jobs[0]?.id || 0;
    setGuide({ newSong: picked.newSong, backup: picked.backup, after });
    if (picked.newSong) {
      setWriting(true);
      const done = await run(() => api.post(`/projects/${projectId}/plan`, body));
      setWriting(false);
      if (done) {
        toast(done.music_started ? t('editor.songRewrittenAuto', { s: project.target_seconds, model: project.music_model })
          : t('editor.songRewritten', { s: project.target_seconds }), 'ok');
      }
      setBackupsVersion((v) => v + 1);
      if (!done) setGuide(null); else if (!done.music_started) setTab('music');
      return;
    }
    setWriting(true);
    const done = await run(() => api.post(`/projects/${projectId}/plan`, body),
      t(picked.backup ? 'editor.replanBackedUp' : 'editor.planStarted'));
    setWriting(false);
    if (!done) setGuide(null);
    setBackupsVersion((v) => v + 1);
  }
  async function regenerate(i) {
    // The scenes continuing from this one start from its last frame, so the server remakes them too.
    let follow = 0;
    if (project.options.continuity) {
      while (project.scenes[i + 1 + follow]?.continues) follow += 1;
    }
    // Scenes that are not finished besides this one and the ones built on it: "continue" makes them too.
    const chain = new Set(Array.from({ length: follow + 1 }, (_, k) => i + k));
    const others = project.scenes.filter((s) => !chain.has(s.idx) && sceneState(s) !== 'done').length;
    const choice = await dialog.choose({
      title: t('editor.regenTitle', { n: i + 1 }),
      body: (
        <>
          <p style={{ marginTop: 0 }}>{t('editor.regenBody')}</p>
          <div className="stack" style={{ gap: 8 }}>
            <div className="small"><b>{t('editor.regenOnlyLabel', { n: i + 1 })}</b>: {follow
              ? t('editor.regenOnlyChain', { k: follow, from: i + 2, to: i + 1 + follow })
              : t('editor.regenOnlyText')}</div>
            <div className="small"><b>{t('editor.regenAllLabel')}</b>: {t('editor.regenAllText', {
              k: follow + others, n: i + 1 })}</div>
          </div>
        </>
      ),
      choices: [
        { value: 'only', label: t('editor.regenOnlyLabel', { n: i + 1 }) },
        { value: 'all', label: t('editor.regenAllLabel'), primary: true },
      ],
    });
    if (!choice) return;
    await run(() => api.post(`/projects/${projectId}/scenes/${i}/regenerate`, { only: choice === 'only' }),
      t(choice === 'only' ? 'editor.regenOnlyStarted' : 'editor.regenStarted', { n: i + 1 }));
  }

  async function removeProject() {
    if (!(await dialog.confirm({
      title: t('editor.deleteTitle'), danger: true, confirmLabel: t('editor.deleteConfirm'),
      body: (
        <>
          <p style={{ marginTop: 0 }}><b>{project.title || `#${project.id}`}</b></p>
          <p>{t('editor.deleteBody')}</p>
          {busy && <div className="alert warn"><Icon name="alert" /><div>{t('editor.deleteRunning')}</div></div>}
        </>
      ),
    }))) return;
    const ok = await run(() => api.del(`/projects/${projectId}`));
    if (ok) { toast(t('editor.projectDeleted'), 'ok'); window.location.hash = '/projects'; }
  }

  const selectScene = (i) => {
    setSelected(i);
    if (i != null) { setSource('scene'); setTab('storyboard'); }
  };

  const ideaStep = { label: t('step.idea'), done: Boolean(project.prompt.trim()) };
  const storyboardStep = { label: t('step.storyboard'), done: project.scenes.length > 0 };
  const clipsStep = { label: t('step.renderClips'), done: project.scenes.length > 0 && clipsReady === project.scenes.length };
  const finalStep = { label: t('step.finalVideo'), done: hasFinal };
  const steps = songMode(o) || autoSong(o)
    ? [ideaStep, { label: t('step.song'), done: Boolean(o.lyrics && o.music_file) }, storyboardStep, clipsStep, finalStep]
    : [ideaStep, storyboardStep, clipsStep,
      { label: t('step.music'), done: project.scenes.length > 0 && (o.music_mode === 'none' || Boolean(o.music_file)) }, finalStep];
  const failedScenes = project.scenes.filter((s) => sceneState(s) === 'failed').length;
  const tabs = [
    ['storyboard', 'layers', t('editor.tabStoryboard'), project.scenes.length ? <span className="count">{project.scenes.length}</span> : null, failedScenes > 0],
    ['music', 'music', t('editor.tabMusic'), null, o.music_mode === 'external' && !o.music_file],
    ['edit', 'wand', t('editor.tabEdit'), null, false],
    ['settings', 'sliders', t('editor.tabSettings'), null, !project.profile_id],
  ];

  return (
    <>
      <a className="crumb" href="#/projects"><Icon name="left" size={14} /> {t('editor.allProjects')}</a>
      <div className="editor-title">
        <input className="title-input" value={title} placeholder={t('editor.projectPlaceholder', { id: project.id })} aria-label={t('editor.projectTitle')}
          onChange={(e) => setTitle(e.target.value)} onBlur={saveTitle}
          onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
        <StatusBadge status={busy ? 'rendering' : project.status} label={busy ? t('status.running') : undefined} />
      </div>
      <Stepper steps={steps} />

      <div className="editor">
        <div className="editor-side">
          {guide && (
            <RebuildGuide project={project} guide={guide} writing={writing} activeJob={busy ? active : null}
              onTab={setTab} onPlan={() => run(() => api.post(`/projects/${projectId}/plan`), t('editor.planStarted'))}
              onMakeSong={() => run(() => api.post(`/projects/${projectId}/music-generate`), t('music.autoStarted', { model: project.music_model }))}
              onRender={() => { setGuide(null); startRender(false); }}
              onCancelJob={() => run(() => api.post(`/jobs/${active.id}/cancel`), t('editor.jobCanceled'))}
              onClose={() => setGuide(null)} />
          )}
          {(!guide || (busy && !['plan', 'music'].includes(active.kind))) && lastJob && (busy || ['failed', 'canceled'].includes(lastJob.status)) && (
            <JobCard job={lastJob} scenes={project.scenes} onSelectScene={selectScene}
              onCancel={async () => {
                if (await dialog.confirm({ title: t('editor.cancelJobTitle'), body: t('editor.cancelJobBody'), confirmLabel: t('editor.cancelJobConfirm'), danger: true })) {
                  run(() => api.post(`/jobs/${lastJob.id}/cancel`), t('editor.jobCanceled'));
                }
              }}
              onResume={() => startRender(true)}
              onPreview={clipsReady > 0 ? startPreview : null} previewJob={previewJob} />
          )}
          <Player project={project} source={source} setSource={setSource} selected={selected} />
          {!busy && !guide && (
            <NextStep project={project} clipsReady={clipsReady} onTab={setTab} onPlan={plan}
              onMakeSong={startMakeSong}
              onRender={() => startRender(false)} onResume={() => startRender(true)}
              onPreview={startPreview} previewBusy={previewBusy} checkingPrompt={checkingPrompt}
              onRecompose={() => run(() => api.post(`/projects/${projectId}/compose`), t('music.composing'))} />
          )}
          {!busy && hasFinal && <SummaryCard project={project} onSelectScene={selectScene} />}
          <SeriesCard project={project} busy={busy} run={run} />
          <BackupsCard projectId={projectId} hasScenes={project.scenes.length > 0} busy={busy} version={backupsVersion}
            onRestored={(p) => { setDirty(false); setProject(p); setScenes(p.scenes.map((s) => ({ ...s }))); }} />
          {lastJob && !busy && lastJob.status === 'succeeded' && (
            <div className="faint small row" style={{ padding: '0 4px' }}>
              <Icon name="check" size={13} /> {t('editor.lastJob', { msg: lastJob.message || t(`job.kind.${lastJob.kind}`) })}
            </div>
          )}
        </div>

        <div className="editor-main card">
          <div className="tabs" role="tablist">
            {tabs.map(([id, icon, label, extra, flag]) => (
              <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'active' : ''} onClick={() => setTab(id)}>
                <Icon name={icon} /> {label} {extra} {flag && <span className="dot-warn" />}
              </button>
            ))}
          </div>

          {tab === 'storyboard' && (
            <Storyboard project={project} scenes={scenes} setScenes={setScenes} dirty={dirty} setDirty={setDirty}
              busy={busy} checkingPrompt={checkingPrompt} selected={selected} onSelect={selectScene} onSave={saveScenes} onReset={resetScenes}
              onRegenerate={regenerate} onPlan={plan} saving={saving} run={run} />
          )}
          {tab === 'music' && (
            <MusicPanel project={project} busy={busy} activeJob={busy ? active : null} clipsReady={clipsReady} run={run}
              setOption={setOption} toast={toast} onPlan={plan}
              onCancelJob={() => run(() => api.post(`/jobs/${active.id}/cancel`), t('editor.jobCanceled'))} />
          )}
          {tab === 'edit' && (
            <div className="stack">
              <p className="muted" style={{ margin: 0 }}>
                {t('editor.editIntro')}
              </p>
              <textarea rows={4} value={instruction} placeholder={t('editor.editPlaceholder')}
                onChange={(e) => setInstruction(e.target.value)} />
              <div className="examples">
                {EDIT_EXAMPLES.map((ex) => <button key={ex} type="button" className="example" onClick={() => setInstruction(t(ex))}>{t(ex)}</button>)}
              </div>
              <div className="row">
                <Button className="primary" icon="send" disabled={busy || !project.scenes.length || instruction.trim().length < 3}
                  onClick={() => run(() => api.post(`/projects/${projectId}/edit`, { instruction }), t('editor.editStarted')).then((r) => r && setInstruction(''))}>
                  {t('editor.applyEdit')}
                </Button>
                {!project.scenes.length && <span className="faint small">{t('editor.planFirst')}</span>}
                {busy && <span className="faint small">{t('editor.waitJob')}</span>}
              </div>
            </div>
          )}
          {tab === 'settings' && (
            <SettingsPanel project={project} profiles={profiles} presets={presets} genres={genres} busy={busy} run={run} onDelete={removeProject} />
          )}
        </div>
      </div>
    </>
  );
}
