import React from 'react';
import { api, fileUrl } from '../api.js';
import { go } from '../App.jsx';
import Icon from '../components/Icon.jsx';
import { Button, Empty, RatioIcon, StatusBadge, fmtDuration, timeAgo, useDialog, useToast } from '../components/kit.jsx';
import { ytStatusLabel } from '../components/editor/PublishPanel.jsx';
import { overallProgress } from '../components/editor/shared.js';
import { markPromptReviewed, reviewAndConfirmPrompt } from '../components/PromptFixer.jsx';
import { enhancePrompt } from '../components/PromptEnhancer.jsx';
import VideoInspiration from '../components/VideoInspiration.jsx';
import { useT, useI18n } from '../i18n.jsx';

const EXAMPLES = ['projects.ex1', 'projects.ex2', 'projects.ex3', 'projects.ex4'];
const DURATIONS = [[15, 'projects.d15'], [30, 'projects.d30'], [60, 'projects.d60'], [180, 'projects.d180']];
const SERIES_CHOICES = [[1, 'projects.single'], [0, 'projects.seriesAuto'], [3, 'projects.seriesN'], [5, 'projects.seriesN'], [10, 'projects.seriesN']];
const MUSIC_MODES = [
  ['none', 'x', 'music.modeNone', 'music.modeNoneDesc'],
  ['external', 'music', 'music.modeExternal', 'music.modeExternalDesc'],
  ['generate', 'sparkles', 'music.modeGenerate', 'music.modeGenerateDesc'],
];
const MUSIC_STYLES = [
  ['instrumental', 'volume', 'music.styleInstrumental', 'music.styleInstrumentalDesc'],
  ['song', 'mic', 'music.styleSong', 'music.styleSongDesc'],
];
const FILTERS = [['all', 'projects.filter.all'], ['active', 'projects.filter.active'], ['done', 'projects.filter.done'], ['draft', 'projects.filter.draft']];

function Composer({ presets, profiles, genres }) {
  const t = useT();
  const { lang } = useI18n();
  const toast = useToast();
  const dialog = useDialog();
  const [form, setForm] = React.useState({
    prompt: '', preset: 'tiktok', target_seconds: 30, profile_id: '',
    genre: 'auto', episodes: 1, music_mode: 'external', music_style: 'instrumental',
  });
  const [custom, setCustom] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [checking, setChecking] = React.useState(false);
  const [enhancing, setEnhancing] = React.useState(false);
  const [inspOpen, setInspOpen] = React.useState(false);
  const [reference, setReference] = React.useState(null); // { text, title } from a reference video
  const reviewedRef = React.useRef('');
  const musicTouched = React.useRef(false);
  const area = React.useRef(null);
  React.useEffect(() => {
    if (profiles[0]) setForm((f) => ({ ...f, profile_id: f.profile_id || profiles[0].id }));
  }, [profiles]);
  React.useEffect(() => {
    if (window.location.hash.includes('?new')) area.current?.focus();
  }, []);

  const activeProfile = profiles.find((p) => String(p.id) === String(form.profile_id)) || profiles[0];
  const hasMusicModel = Boolean(activeProfile?.music_model?.trim());
  React.useEffect(() => {
    if (form.music_mode === 'generate' && !hasMusicModel) {
      setForm((f) => ({ ...f, music_mode: 'external' }));
    }
  }, [form.music_mode, hasMusicModel]);

  const preset = presets.find((p) => p.id === form.preset);
  const tooLong = preset && Number(form.target_seconds) > preset.max_seconds;
  const genre = genres.find((g) => g.id === form.genre);
  const seriesOk = Boolean(genre?.series);
  const series = seriesOk && Number(form.episodes) !== 1;
  const activeMusicMode = MUSIC_MODES.find(([id]) => id === form.music_mode) || MUSIC_MODES[1];
  const activeMusicStyle = MUSIC_STYLES.find(([id]) => id === form.music_style) || MUSIC_STYLES[0];

  function pickGenre(id) {
    setForm((f) => {
      const next = { ...f, genre: id };
      if (id === 'music_video' && !musicTouched.current) {
        next.music_style = 'song';
        if (next.music_mode === 'none') next.music_mode = hasMusicModel ? 'generate' : 'external';
      }
      return next;
    });
  }

  async function checkPrompt() {
    if (busy || checking || !form.prompt.trim()) return;
    setChecking(true);
    const res = await reviewAndConfirmPrompt({
      prompt: form.prompt, genre: form.genre, preset: form.preset, target_seconds: form.target_seconds,
      language: lang === 'en' ? 'en-US' : 'id-ID', profile_id: form.profile_id || profiles[0]?.id,
      dialog, toast, t, mode: 'manual',
    });
    setChecking(false);
    if (res.action === 'apply') {
      setForm((f) => ({ ...f, prompt: res.prompt }));
      reviewedRef.current = res.prompt.trim();
      toast(t('fixer.applied'), 'ok');
    } else if (res.action === 'ok') {
      reviewedRef.current = form.prompt.trim();
    }
  }

  const language = lang === 'en' ? 'en-US' : 'id-ID';

  async function enhance() {
    if (busy || checking || enhancing || !form.prompt.trim()) return;
    setEnhancing(true);
    const next = await enhancePrompt({
      prompt: form.prompt, genre: form.genre, preset: form.preset, target_seconds: form.target_seconds,
      language, profile_id: form.profile_id || profiles[0]?.id, dialog, toast, t,
    });
    setEnhancing(false);
    if (next) {
      setForm((f) => ({ ...f, prompt: next }));
      toast(t('enhance.applied'), 'ok');
    }
  }

  function applyInspiration({ prompt, reference: ref, title, genre: suggested, plan }) {
    setInspOpen(false);
    const genreId = form.genre === 'auto' && genres.some((g) => g.id === suggested) ? suggested : form.genre;
    const attached = ref ? { text: ref, title } : null;
    setForm((f) => ({ ...f, prompt, genre: genreId }));
    setReference(attached);
    if (plan) create(null, { prompt, genre: genreId, reference: attached, plan: true });
    else area.current?.focus();
  }

  // opts (from a reference video): { prompt, genre, reference, plan } — plan queues the storyboard right away
  async function create(e, opts = {}) {
    e?.preventDefault();
    if (busy || checking) return;
    const trimmed = (opts.prompt ?? form.prompt).trim();
    if (!trimmed) { area.current?.focus(); return; }
    setBusy(true);
    let finalPrompt = opts.prompt ?? form.prompt;
    let reviewed = Boolean(opts.plan) || reviewedRef.current === trimmed;
    const ref = opts.reference !== undefined ? opts.reference : reference;
    if (profiles.length > 0 && !reviewed) {
      setChecking(true);
      const res = await reviewAndConfirmPrompt({
        prompt: form.prompt, genre: form.genre, preset: form.preset, target_seconds: form.target_seconds,
        language: lang === 'en' ? 'en-US' : 'id-ID', profile_id: form.profile_id || profiles[0]?.id,
        dialog, toast, t, mode: 'beforeStart',
      });
      setChecking(false);
      if (res.action === 'cancel') {
        setBusy(false);
        return;
      }
      if (res.action === 'apply') {
        finalPrompt = res.prompt;
        setForm((f) => ({ ...f, prompt: res.prompt }));
      }
      if (res.reviewed) {
        reviewed = true;
        reviewedRef.current = finalPrompt.trim();
      }
    }
    try {
      const { genre: formGenre, episodes, music_mode, music_style, ...rest } = form;
      const genreId = opts.genre || formGenre;
      const project = await api.post('/projects', {
        ...rest, prompt: finalPrompt, target_seconds: Number(form.target_seconds), profile_id: form.profile_id ? Number(form.profile_id) : null,
        options: {
          genre: genreId,
          episodes: genres.find((g) => g.id === genreId)?.series ? Number(episodes) : 1,
          music_mode,
          music_style,
          ...(ref?.text ? { reference_video: ref.text } : {}),
        },
      });
      if (reviewed) markPromptReviewed(project.id, finalPrompt);
      if (opts.plan) {
        try {
          await api.post(`/projects/${project.id}/plan`);
          toast(t('editor.planStarted'), 'ok');
        } catch (err) {
          toast(err.message, 'bad');
        }
      }
      go(`/projects/${project.id}`);
    } catch (err) {
      toast(err.message, 'bad');
      setBusy(false);
    }
  }

  return (
    <>
    {inspOpen && (
      <VideoInspiration profileId={form.profile_id || profiles[0]?.id} language={language}
        targetSeconds={form.target_seconds} onClose={() => setInspOpen(false)} onUse={applyInspiration} />
    )}
    <form className="card composer" onSubmit={create}>
      <div className="composer-body">
        <div>
          <h2 style={{ display: 'flex', alignItems: 'center', gap: 8 }}><Icon name="sparkles" /> {t('projects.composerTitle')}</h2>
          <p className="muted small" style={{ margin: '4px 0 0' }}>{t('projects.composerHint')}</p>
        </div>
        <textarea ref={area} value={form.prompt} placeholder={t('projects.promptPlaceholder')}
          onChange={(e) => setForm({ ...form, prompt: e.target.value })}
          onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') create(); }} />
        <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
          <Button type="button" icon="film" className="sm" disabled={busy || !profiles.length} onClick={() => setInspOpen(true)}>
            {t('insp.open')}
          </Button>
          {reference && (
            <span className="ref-chip" title={reference.text}>
              <Icon name="link" size={13} />
              <span>{t('insp.attached')}{reference.title ? `: ${reference.title}` : ''}</span>
              <button type="button" className="btn ghost icon sm" aria-label={t('insp.detach')} title={t('insp.detach')}
                onClick={() => setReference(null)}><Icon name="x" size={12} /></button>
            </span>
          )}
        </div>
        {!form.prompt && (
          <div className="examples">
            {EXAMPLES.map((ex) => <button type="button" key={ex} className="example" onClick={() => setForm({ ...form, prompt: t(ex) })}>{t(ex)}</button>)}
          </div>
        )}
        {genres.length > 0 && (
          <div>
            <div className="opt-label">{t('projects.genre')}</div>
            <div className="chips">
              {genres.map((g) => (
                <button type="button" key={g.id} className={`chip${form.genre === g.id ? ' active' : ''}`} title={t(`genre.${g.id}.hint`)}
                  onClick={() => pickGenre(g.id)}>{t(`genre.${g.id}`)}</button>
              ))}
            </div>
            <p className="faint small" style={{ margin: '8px 0 0' }}>{t(`genre.${form.genre}.hint`)}</p>
          </div>
        )}
        {seriesOk && (
          <div>
            <div className="opt-label">{t('projects.format')}</div>
            <div className="chips">
              {SERIES_CHOICES.map(([n, label]) => (
                <button type="button" key={n} className={`chip${Number(form.episodes) === n ? ' active' : ''}`}
                  onClick={() => setForm({ ...form, episodes: n })}>{t(label, { n })}</button>
              ))}
            </div>
            {series && <p className="faint small" style={{ margin: '8px 0 0' }}>{t('projects.seriesHint')}</p>}
          </div>
        )}
        <div>
          <div className="opt-label">{t('projects.platform')}</div>
          <div className="chips">
            {presets.map((p) => (
              <button type="button" key={p.id} className={`chip${form.preset === p.id ? ' active' : ''}`}
                onClick={() => setForm({ ...form, preset: p.id })}>
                <RatioIcon aspect={p.aspect} /> {p.label} <span className="faint small">{p.aspect}</span>
              </button>
            ))}
          </div>
        </div>
        <div>
          <div className="opt-label">{t(series ? 'projects.durationPerEpisode' : 'projects.duration')}</div>
          <div className="chips">
            {DURATIONS.map(([s, label]) => (
              <button type="button" key={s} className={`chip${!custom && Number(form.target_seconds) === s ? ' active' : ''}`}
                onClick={() => { setCustom(false); setForm({ ...form, target_seconds: s }); }}>{t(label)}</button>
            ))}
            <span className={`chip${custom ? ' active' : ''}`} onClick={() => setCustom(true)}>
              {t('projects.custom')}
              {custom && <input type="number" min={5} max={3600} autoFocus value={form.target_seconds}
                onChange={(e) => setForm({ ...form, target_seconds: e.target.value })} />}
              {custom && <span className="faint small">{t('time.seconds')}</span>}
            </span>
          </div>
          {tooLong && <p className="small" style={{ color: 'var(--warn)', margin: '8px 0 0' }}>
            {t('projects.tooLong', { label: preset.label, max: fmtDuration(preset.max_seconds, t) })}</p>}
          {Number(form.target_seconds) >= 120 && !tooLong && <p className="faint small" style={{ margin: '8px 0 0' }}>
            {t('projects.longVideo')}</p>}
        </div>
        <div>
          <div className="opt-label">{t('projects.music')}</div>
          <div className="chips">
            {MUSIC_MODES.map(([id, icon, label, desc]) => {
              const disabled = id === 'generate' && !hasMusicModel;
              return (
                <button type="button" key={id} className={`chip${form.music_mode === id ? ' active' : ''}`}
                  disabled={disabled} title={disabled ? t('music.modeGenerateNoModel') : t(desc)}
                  onClick={() => { musicTouched.current = true; setForm({ ...form, music_mode: id }); }}>
                  <Icon name={icon} size={14} /> {t(label)}
                </button>
              );
            })}
          </div>
          <p className="faint small" style={{ margin: '8px 0 0' }}>
            {t(activeMusicMode[3])}
            {form.music_mode === 'generate' && activeProfile?.music_model ? ` (${activeProfile.music_model})` : ''}
            {!hasMusicModel && form.music_mode !== 'generate' ? ` ${t('music.modeGenerateNoModel')}` : ''}
          </p>
        </div>
        {form.music_mode !== 'none' && (
          <div>
            <div className="opt-label">{t('projects.musicType')}</div>
            <div className="chips">
              {MUSIC_STYLES.map(([id, icon, label, desc]) => (
                <button type="button" key={id} className={`chip${form.music_style === id ? ' active' : ''}`} title={t(desc)}
                  onClick={() => { musicTouched.current = true; setForm({ ...form, music_style: id }); }}>
                  <Icon name={icon} size={14} /> {t(label)}
                </button>
              ))}
            </div>
            <p className="faint small" style={{ margin: '8px 0 0' }}>{t(activeMusicStyle[3])}</p>
          </div>
        )}
      </div>
      <div className="composer-foot">
        <label className="row small muted">
          <Icon name="server" /> {t('projects.profile')}
          <select value={form.profile_id} onChange={(e) => setForm({ ...form, profile_id: e.target.value })}>
            <option value="">{t('common.selectedProfile')}</option>
            {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <div className="row">
          <span className="kbd">⌘/Ctrl + Enter</span>
          <Button type="button" icon="layers" loading={enhancing}
            disabled={busy || checking || enhancing || !form.prompt.trim() || !profiles.length} onClick={enhance}
            title={t('enhance.hint')}>
            {t('enhance.btn')}
          </Button>
          <Button type="button" icon="wand" loading={checking && !busy}
            disabled={busy || enhancing || !form.prompt.trim() || !profiles.length} onClick={checkPrompt}>
            {t('fixer.checkBtn')}
          </Button>
          <Button className="primary" icon="sparkles" loading={busy} type="submit" disabled={!form.prompt.trim() || checking}>
            {checking && busy ? t('fixer.checking') : t('projects.create')}
          </Button>
        </div>
      </div>
    </form>
    </>
  );
}

function Thumb({ project }) {
  const t = useT();
  const ref = React.useRef(null);
  const src = project.files?.includes('final.mp4') ? fileUrl(project.id, 'final.mp4', project.updated_at)
    : project.files?.includes('preview.mp4') ? fileUrl(project.id, 'preview.mp4', project.updated_at)
      : project.thumb_clip ? fileUrl(project.id, project.thumb_clip) : null;
  const job = project.active_job;
  const progress = job ? overallProgress(job, project.clips_ready, project.scene_count)
    : project.scene_count ? project.clips_ready / project.scene_count : 0;
  return (
    <div className="pthumb"
      onMouseEnter={() => ref.current?.play().catch(() => {})}
      onMouseLeave={() => { if (ref.current) { ref.current.pause(); ref.current.currentTime = 1; } }}>
      {src
        ? <video ref={ref} src={`${src}#t=1`} muted loop playsInline preload="metadata" />
        : <div className="placeholder"><Icon name="film" size={26} strokeWidth={1.5} />{project.scene_count ? t('projects.sceneCount', { n: project.scene_count }) : t('projects.noVideo')}</div>}
      <div className="overlay">
        <StatusBadge status={job ? job.status : project.status} label={job ? `${Math.round(progress * 100)}%` : undefined} />
        {project.publish_summary && (
          <span className={`yt-pill yt-${project.publish_summary.status}`} title={`YouTube: ${ytStatusLabel(project.publish_summary.status, t)}`}>
            <Icon name="youtube" size={11} /> {ytStatusLabel(project.publish_summary.status, t)}
          </span>
        )}
      </div>
      {project.total_seconds > 0 && <span className="dur">{fmtDuration(project.total_seconds, t)}</span>}
      {(job || (project.status !== 'done' && progress > 0)) && <div className="bar"><div style={{ width: `${progress * 100}%` }} /></div>}
    </div>
  );
}

export default function Projects() {
  const t = useT();
  const { lang } = useI18n();
  const toast = useToast();
  const dialog = useDialog();
  const [projects, setProjects] = React.useState(null);
  const [profiles, setProfiles] = React.useState([]);
  const [presets, setPresets] = React.useState([]);
  const [genres, setGenres] = React.useState([]);
  const [query, setQuery] = React.useState('');
  const [filter, setFilter] = React.useState('all');

  const loadProjects = React.useCallback(() => api.get('/projects').then(setProjects).catch((e) => toast(e.message, 'bad')), [toast]);
  React.useEffect(() => {
    loadProjects();
    api.get('/profiles').then(setProfiles).catch(() => {});
    api.get('/presets').then(setPresets).catch(() => {});
    api.get('/genres').then(setGenres).catch(() => {});
  }, [loadProjects]);

  const anyActive = projects?.some((p) => p.active_job);
  React.useEffect(() => {
    if (!anyActive) return undefined;
    const t = setInterval(() => { if (!document.hidden) loadProjects(); }, 5000);
    return () => clearInterval(t);
  }, [anyActive, loadProjects]);

  // The whole project goes: scenes, clips, backups, song and final video. A running job is stopped first.
  async function removeProject(e, p) {
    e.preventDefault();
    e.stopPropagation();
    const name = p.title || p.prompt || `#${p.id}`;
    const ok = await dialog.confirm({
      title: t('editor.deleteTitle'), danger: true, confirmLabel: t('editor.deleteConfirm'),
      body: (
        <>
          <p style={{ marginTop: 0 }}><b>{name}</b></p>
          <p>{t('editor.deleteBody')}</p>
          {p.active_job && <div className="alert warn"><Icon name="alert" /><div>{t('editor.deleteRunning')}</div></div>}
        </>
      ),
    });
    if (!ok) return;
    try {
      await api.del(`/projects/${p.id}`);
      setProjects((list) => (list || []).filter((x) => x.id !== p.id));
      toast(t('editor.projectDeleted'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    }
  }

  const presetById = Object.fromEntries(presets.map((p) => [p.id, p]));
  const q = query.trim().toLowerCase();
  const shown = (projects || []).filter((p) => {
    if (q && !`${p.title} ${p.prompt}`.toLowerCase().includes(q)) return false;
    if (filter === 'active') return Boolean(p.active_job);
    if (filter === 'done') return p.status === 'done';
    if (filter === 'draft') return !p.active_job && p.status !== 'done';
    return true;
  });

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t('projects.title')}</h1>
          <p className="muted">{t('projects.subtitle')}</p>
        </div>
      </div>

      {!profiles.length && projects && (
        <div className="alert warn" style={{ marginBottom: 16 }}>
          <Icon name="alert" />
          <div>{t('projects.noProfile')} <a href="#/settings">{t('projects.addEndpoint')}</a> {t('projects.noProfileAfter')}</div>
        </div>
      )}

      <Composer presets={presets} profiles={profiles} genres={genres} />

      <div className="toolbar">
        <div className="row">
          <h2>{t('projects.mine')}</h2>
          {projects && <span className="badge">{projects.length}</span>}
        </div>
        <div className="row">
          <div className="chips">
            {FILTERS.map(([id, label]) => (
              <button key={id} className={`chip${filter === id ? ' active' : ''}`} onClick={() => setFilter(id)}>{t(label)}</button>
            ))}
          </div>
          <div className="input-icon">
            <Icon name="search" />
            <input placeholder={t('projects.search')} value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
        </div>
      </div>

      {!projects && <Empty icon="loader" title={t('projects.loading')} />}
      {projects && !projects.length && <div className="card"><Empty title={t('projects.empty')}>{t('projects.emptyHint')}</Empty></div>}
      {projects && projects.length > 0 && !shown.length && <div className="card"><Empty icon="search" title={t('projects.noMatch')}>{t('projects.noMatchHint')}</Empty></div>}

      <div className="pgrid">
        {shown.map((p) => (
          <a key={p.id} className="pcard" href={`#/projects/${p.id}`}>
            <button type="button" className="pcard-delete" title={t('projects.delete')} aria-label={t('projects.delete')}
              onClick={(e) => removeProject(e, p)}><Icon name="trash" size={14} /></button>
            <Thumb project={p} />
            <div className="pcard-body">
              <div className="pcard-title">{p.title || p.prompt || `Project #${p.id}`}</div>
              {p.active_job && <div className="small muted ellipsis">{p.active_job.message || t('projects.processing')}</div>}
              <div className="pcard-meta">
                <span className="row" style={{ gap: 5 }}><RatioIcon aspect={presetById[p.preset]?.aspect} size={11} />{presetById[p.preset]?.label || p.preset}</span>
                {p.options?.genre && p.options.genre !== 'auto' && <span>{t(`genre.${p.options.genre}`)}</span>}
                {p.options?.series_outline?.episodes?.length > 0 && <span className="badge info">{t('projects.episodeBadge', { n: p.options.episode || 1, total: p.options.series_outline.episodes.length })}</span>}
                {p.scene_count > 0 && <span>{t('projects.clipProgress', { ready: p.clips_ready, total: p.scene_count })}</span>}
                <span>{timeAgo(p.updated_at, t, lang === 'en' ? 'en-US' : 'id-ID')}</span>
              </div>
            </div>
          </a>
        ))}
      </div>
    </>
  );
}
