import React from 'react';
import { createPortal } from 'react-dom';
import { fileUrl } from '../../api.js';
import Icon from '../Icon.jsx';
import { api } from '../../api.js';
import { Button, Empty, StatusBadge, Switch, fmtClock, fmtDuration } from '../kit.jsx';
import { SCENE_LABEL, sceneState, totalSeconds } from './shared.js';
import SceneTrack from './SceneTrack.jsx';
import { useT } from '../../i18n.jsx';

const STATES = [['done', 'sb.stateDone'], ['running', 'sb.stateRunning'], ['failed', 'sb.stateFailed'], ['stale', 'sb.stateStale'], ['pending', 'sb.statePending']];

/**
 * Sticky bar above the scene list: where you are, previous / next, a jump per clip
 * state (cycles through the scenes in that state) and the whole-video track.
 */
/**
 * Every scene as a large tile (easy to tap on a phone, still fine at 100+ scenes),
 * with a filter per clip state. Opens as a bottom sheet on phones.
 */
function ScenePicker({ scenes, starts, states, at, onPick, onClose }) {
  const t = useT();
  const [filter, setFilter] = React.useState('all');
  const gridRef = React.useRef(null);
  const counts = {};
  states.forEach((st) => { counts[st] = (counts[st] || 0) + 1; });
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    gridRef.current?.querySelector('.cur')?.scrollIntoView({ block: 'center' });
    return () => { window.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const shown = scenes.map((s, i) => i).filter((i) => filter === 'all' || states[i] === filter);
  return createPortal(
    <div className="modal-backdrop sheet-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal sheet" role="dialog" aria-modal="true" aria-label={t('sb.pickTitle')}>
        <div className="sheet-grip" aria-hidden="true" />
        <div className="row between" style={{ marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>{t('sb.pickTitle')}</h2>
          <button className="btn ghost icon" onClick={onClose} aria-label={t('action.close')}><Icon name="x" /></button>
        </div>
        <div className="sheet-filters">
          <button type="button" className={`clip-count${filter === 'all' ? ' on' : ''}`} onClick={() => setFilter('all')}>
            <b>{scenes.length}</b> <span>{t('sb.pickAll')}</span>
          </button>
          {STATES.filter(([st]) => counts[st]).map(([st, label]) => (
            <button key={st} type="button" className={`clip-count ${st}${filter === st ? ' on' : ''}`} onClick={() => setFilter(st)}>
              <i /> <b>{counts[st]}</b> <span>{t(label)}</span>
            </button>
          ))}
        </div>
        <div className="pick-grid" ref={gridRef}>
          {shown.map((i) => (
            <button key={scenes[i].id || `new-${i}`} type="button" className={`pick ${states[i]}${i === at ? ' cur' : ''}`}
              onClick={() => { onClose(); onPick(i); }}
              aria-label={`${t('sb.sceneN', { n: i + 1 })} · ${t(SCENE_LABEL[states[i]])}`}>
              <b>{i + 1}</b>
              <span className="mono">{fmtClock(starts[i])}</span>
            </button>
          ))}
        </div>
      </div>
    </div>,
    document.body,
  );
}

function SceneNav({ navRef, scenes, starts, selected, current, view, stuck, onJump }) {
  const t = useT();
  const [picking, setPicking] = React.useState(false);
  const states = scenes.map(sceneState);
  const counts = {};
  states.forEach((st) => { counts[st] = (counts[st] || 0) + 1; });
  // The selected scene while it is on screen, otherwise the first scene in view.
  const selVisible = selected != null && view && selected >= view[0] && selected <= view[1];
  const at = selVisible ? selected : current ?? selected ?? 0;
  const scene = scenes[at];
  const nextIn = (st) => {
    for (let k = 1; k <= scenes.length; k += 1) {
      const i = (at + k) % scenes.length;
      if (states[i] === st) return i;
    }
    return null;
  };
  return (
    <div ref={navRef} className={`sb-nav${stuck ? ' stuck' : ''}`}>
      <div className="sb-nav-row">
        <div className="sb-nav-pos">
          <button className="btn icon sm" disabled={at <= 0} onClick={() => onJump(at - 1)}
            title={t('sb.prevScene')} aria-label={t('sb.prevScene')}><Icon name="left" size={15} /></button>
          <button className="btn icon sm" disabled={at >= scenes.length - 1} onClick={() => onJump(at + 1)}
            title={t('sb.nextScene')} aria-label={t('sb.nextScene')}><Icon name="chevron" size={15} /></button>
          {scene && (
            <button type="button" className="sb-nav-where" onClick={() => setPicking(true)} title={t('sb.pickTitle')}>
              <Icon name="grid" size={14} />
              <b>{t('sb.sceneN', { n: at + 1 })}</b><span className="faint">/{scenes.length}</span>
              <span className="mono faint">{fmtClock(starts[at])}–{fmtClock(starts[at] + Number(scene.duration || 0))}</span>
              <Icon name="down" size={13} className="faint" />
            </button>
          )}
        </div>
        <div className="sb-nav-states">
          {STATES.filter(([st]) => counts[st]).map(([st, label]) => (
            <button key={st} type="button" className={`clip-count ${st}`} onClick={() => { const i = nextIn(st); if (i != null) onJump(i); }}
              title={t('sb.jumpState', { state: t(label) })}>
              <i /> <b>{counts[st]}</b> <span>{t(label)}</span>
            </button>
          ))}
          {stuck && (
            <button className="btn ghost icon sm" onClick={() => onJump(0, true)} title={t('sb.toTop')} aria-label={t('sb.toTop')}>
              <Icon name="up" size={15} />
            </button>
          )}
        </div>
      </div>
      <SceneTrack scenes={scenes} selected={selected} current={current} view={view} onPick={onJump} />
      {picking && <ScenePicker scenes={scenes} starts={starts} states={states} at={at} onPick={onJump} onClose={() => setPicking(false)} />}
    </div>
  );
}

/** Mounts the clip preview only near the viewport, so 100 scenes do not load 100 videos at once. */
function LazyThumb({ src }) {
  const ref = React.useRef(null);
  const [near, setNear] = React.useState(typeof IntersectionObserver === 'undefined');
  React.useEffect(() => {
    if (near || !ref.current) return undefined;
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setNear(true); io.disconnect(); } }, { rootMargin: '400px 0px' });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [near]);
  return <span ref={ref} className="lazy-thumb">{near ? <video src={`${src}#t=0.5`} muted preload="metadata" /> : <Icon name="film" />}</span>;
}

const BIBLE_FIELDS = [
  ['bible_character', 'sb.character', 'sb.characterHint', 4],
  ['bible_world', 'sb.world', 'sb.worldHint', 3],
  ['bible_style', 'sb.style', 'sb.styleHint', 2],
  ['bible_locations', 'sb.locations', 'sb.locationsHint', 5],
];

// "Name: look" per line → the names, for the scene's location picker.
export const locationNames = (text) => (text || '').split('\n')
  .map((line) => line.split(':')[0].trim()).filter((name, i, all) => name && all.indexOf(name) === i);

function BibleCard({ project, busy, run }) {
  const t = useT();
  const o = project.options;
  const saved = Object.fromEntries(BIBLE_FIELDS.map(([k]) => [k, o[k] || '']));
  const [form, setForm] = React.useState(saved);
  const [open, setOpen] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const savedKey = JSON.stringify(saved);
  React.useEffect(() => { setForm(JSON.parse(savedKey)); }, [savedKey]);
  const changed = BIBLE_FIELDS.some(([k]) => form[k] !== saved[k]);
  const empty = BIBLE_FIELDS.every(([k]) => !saved[k]);

  async function save() {
    setSaving(true);
    await run(() => api.patch(`/projects/${project.id}`, { options: form }), t('sb.bibleSaved'));
    setSaving(false);
  }

  return (
    <div className="card flat" style={{ marginBottom: 14, padding: 14 }}>
      <div className="row between" style={{ cursor: 'pointer' }} onClick={() => setOpen(!open)}>
        <div className="row" style={{ gap: 10 }}>
          <Icon name="chevron" className={`chev${open ? ' open' : ''}`} />
          <div>
            <b>{t('sb.bibleTitle')}</b>
            <div className="faint small">
              {empty ? t('sb.bibleEmpty') : t('sb.bibleFilled')}
            </div>
          </div>
        </div>
        {!open && !empty && <span className="badge ok"><span className="dot" />{t('sb.active')}</span>}
      </div>
      {open && (
        <div className="stack" style={{ marginTop: 14 }}>
          {BIBLE_FIELDS.map(([key, label, hint, rows]) => (
            <label key={key} className="field"><span>{t(label)} <span className="hint">— {t(hint)}</span></span>
              <textarea rows={rows} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />
            </label>
          ))}
          <div className="row">
            <Button className="primary sm" icon="check" loading={saving} disabled={!changed} onClick={save}>{t('action.save')}</Button>
            {changed && <button className="btn ghost sm" onClick={() => setForm(saved)}>{t('action.discard')}</button>}
            <span className="faint small">{t('sb.bibleNote')}{busy ? t('sb.bibleNoteBusy') : ''}.</span>
          </div>
        </div>
      )}
    </div>
  );
}

// Length of the clip prompt the render will send (visual prompt + what the server adds
// around it), against the video model's cap. null when there is no cap or no estimate yet.
export function promptBudget(scene, limit) {
  if (!limit || scene.prompt_overhead == null) return null;
  const own = (scene.visual_prompt || '').trim().length;
  const chars = own + scene.prompt_overhead;
  const level = own + scene.prompt_min_overhead > limit ? 'bad' : chars > limit ? 'warn' : 'ok';
  return { chars, limit, level };
}

// The job message names the scene it works on ("Scene 23: …"); show it on that scene's row.
function liveNoteFor(job, index, state) {
  if (!job || state !== 'running' || !job.message) return null;
  const m = /^Scene (\d+)\b/i.exec(job.message);
  return m && Number(m[1]) === index + 1 ? job.message.replace(/^Scene \d+:\s*/i, '') : null;
}

function SceneCard({ scene, index, count, start, project, open, selected, busy, liveJob, dirty, onToggle, onChange, onMove, onRemove, onRegenerate }) {
  const t = useT();
  const state = sceneState(scene);
  const clip = scene.clip_file && (state === 'done' || state === 'stale') ? fileUrl(project.id, scene.clip_file, scene.clip_version) : null;
  const budget = promptBudget(scene, project.prompt_limit);
  const liveNote = liveNoteFor(liveJob, index, state);

  return (
    <div data-idx={index} className={`scene${selected ? ' selected' : ''}${state === 'failed' ? ' failed' : ''}`}>
      <div className="scene-head" onClick={onToggle}>
        <Icon name="chevron" className={`chev${open ? ' open' : ''}`} />
        <span className="scene-num">{index + 1}</span>
        <div className="scene-thumb">
          {clip ? <LazyThumb src={clip} /> : <Icon name={state === 'running' ? 'loader' : 'film'} className={state === 'running' ? 'spin' : ''} />}
        </div>
        <div className="scene-summary">
          <div className="scene-meta">
            <span className="mono" title={t('sb.timeRange')}>{fmtClock(start)}–{fmtClock(start + Number(scene.duration || 0))} · {t('sb.secsShort', { n: Math.round(Number(scene.duration) * 10) / 10 })}</span>
            {scene.location && <span className="loc ellipsis"><Icon name="pin" size={11} /> {scene.location}</span>}
            {scene.continues && index > 0 && <span className="cont" title={t('sb.contPrev')}><Icon name="link" size={11} /> {t('sb.contShort')}</span>}
            {state === 'done' && scene.clip_gen_seconds != null && (
              <span className="gen-time mono" title={t('sb.clipMadeIn', { dur: fmtDuration(scene.clip_gen_seconds, t) }) + (scene.clip_attempts > 1 ? ' · ' + t('sb.attempts', { n: scene.clip_attempts }) : '')}>
                <Icon name="clock" size={11} />{fmtClock(scene.clip_gen_seconds)}{scene.clip_attempts > 1 && <span style={{ color: 'var(--warn)' }}>×{scene.clip_attempts}</span>}
              </span>
            )}
          </div>
          <div className="v clamp-2">{scene.visual_prompt || <span className="faint">{t('sb.emptyVisual')}</span>}</div>
          <div className="n ellipsis"><Icon name="mic" size={11} /> {scene.narration || <span className="faint">{t('sb.noNarration')}</span>}</div>
          {liveNote && <div className="scene-live ellipsis"><Icon name="loader" size={11} className="spin" /> {liveNote}</div>}
          {state === 'failed' && scene.clip_error && <div className="scene-err ellipsis"><Icon name="alert" size={11} /> {scene.clip_error}</div>}
        </div>
        {scene.id && <StatusBadge status={state === 'done' ? 'succeeded' : state === 'running' ? 'running' : state === 'failed' ? 'failed' : state === 'stale' ? 'stale' : 'pending'}
          label={t(SCENE_LABEL[state])} />}
      </div>
      {open && (
        <div className="scene-body">
          {state === 'done' && scene.clip_gen_seconds != null && (
            <div className="faint small row" style={{ gap: 6 }}>
              <Icon name="clock" size={13} /> {t('sb.clipMadeInLabel')} <b style={{ color: 'var(--text)' }}>{fmtDuration(scene.clip_gen_seconds, t)}</b>
              {scene.clip_attempts > 1 && <span>· {t('sb.succeededAttempt', { n: scene.clip_attempts })}</span>}
            </div>
          )}
          {scene.clip_error && state === 'failed' && (
            <div className="alert bad"><Icon name="alert" /><div>
              <strong>{t('sb.clipFailed')}</strong> {scene.clip_error}
              {/hak cipta|filter konten|copyright|content filter/i.test(scene.clip_error) && <div className="small muted" style={{ marginTop: 4 }}>
                {t('sb.clipFailedTip')}</div>}
            </div></div>
          )}
          {scene.clip_error && state !== 'failed' && (
            <div className="alert warn"><Icon name="alert" /><div>
              {/^Frame terakhir belum dicek/.test(scene.clip_error)
                ? <><strong>{t('sb.clipEndUnchecked')}</strong> {t('sb.clipEndUncheckedHint')}</>
                : <><strong>{t('sb.clipEndWarning')}</strong> {scene.clip_error}</>}
            </div></div>
          )}
          <label className="field"><span>{t('sb.visualLabel')} <span className="hint">{t('sb.visualHint')}</span></span>
            <textarea rows={3} value={scene.visual_prompt} onChange={(e) => onChange('visual_prompt', e.target.value)} />
            {budget && (
              <span className="small mono" style={{ color: budget.level === 'bad' ? 'var(--bad)' : budget.level === 'warn' ? 'var(--warn)' : undefined }}
                title={t('sb.promptCharsTitle')}>
                {t('sb.promptChars', { n: budget.chars, max: budget.limit })}
                {budget.level === 'warn' && <> · {t('sb.promptTrimmed')}</>}
                {budget.level === 'bad' && <> · {t('sb.promptTooLong')}</>}
              </span>
            )}
          </label>
          <label className="field"><span>{t('sb.narrationLabel')} <span className="hint">{t('sb.narrationHint')}</span></span>
            <textarea rows={2} value={scene.narration || ''} onChange={(e) => onChange('narration', e.target.value)} />
          </label>
          <label className="field"><span>{t('sb.locationLabel')} <span className="hint">— {t('sb.locationHint')}</span></span>
            <input list="sav-locations" value={scene.location || ''} placeholder={t('sb.locationNone')}
              onChange={(e) => onChange('location', e.target.value)} />
          </label>
          {index > 0 && (
            <Switch checked={scene.continues} onChange={(v) => onChange('continues', v)} label={t('sb.continuesLabel')}
              hint={t('sb.continuesHint')} />
          )}
          <div className="row between">
            <label className="field" style={{ width: 150 }}>{t('sb.durationLabel')}
              <input type="number" min={1} max={30} value={scene.duration} onChange={(e) => onChange('duration', e.target.value)} />
            </label>
            <div className="scene-actions">
              <button className="btn ghost icon sm" title={t('sb.moveUp')} disabled={busy || index === 0} onClick={() => onMove(-1)}><Icon name="up" /></button>
              <button className="btn ghost icon sm" title={t('sb.moveDown')} disabled={busy || index === count - 1} onClick={() => onMove(1)}><Icon name="down" /></button>
              {scene.id && (
                <Button className="sm" icon="refresh" disabled={busy || dirty} onClick={onRegenerate}
                  title={dirty ? t('sb.saveFirst') : t('sb.regenTitle')}>{t('sb.regenerate')}</Button>
              )}
              <Button className="danger sm" icon="trash" disabled={busy} onClick={onRemove}>{t('action.delete')}</Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default function Storyboard({ project, scenes, setScenes, dirty, setDirty, busy, liveJob, checkingPrompt, selected, onSelect,
  onSave, onReset, onRegenerate, onPlan, saving, run }) {
  const t = useT();
  const [open, setOpen] = React.useState(() => new Set());
  const keyOf = (s, i) => s.id || `new-${i}`;
  const allOpen = scenes.length > 0 && scenes.every((s, i) => open.has(keyOf(s, i)));

  const listRef = React.useRef(null);
  const navRef = React.useRef(null);
  // Where a selection came from: 'header' (already in view, opened by the click),
  // 'nav' (the navigator scrolls itself and keeps the scene closed) or null (outside,
  // e.g. the job card or summary: open it and scroll to it).
  const origin = React.useRef(null);
  const [where, setWhere] = React.useState({ first: null, last: null, stuck: false });

  // Space the sticky navigator takes at the top of the window.
  const navOffset = () => {
    const nav = navRef.current;
    if (!nav) return 0;
    return (parseFloat(getComputedStyle(nav).top) || 0) + nav.offsetHeight + 10;
  };
  const scrollToScene = (i, smooth = true) => {
    const el = listRef.current?.querySelector(`[data-idx="${i}"]`);
    if (!el) return;
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - navOffset(), behavior: smooth ? 'smooth' : 'auto' });
  };
  const jump = (i, top = false) => {
    if (i == null || i < 0 || i >= scenes.length) return;
    if (top) { listRef.current?.parentElement?.scrollIntoView({ behavior: 'smooth', block: 'start' }); return; }
    scrollToScene(i, Math.abs(i - (where.first ?? 0)) < 40);
    if (i !== selected) { origin.current = 'nav'; onSelect(i); }
  };

  React.useEffect(() => {
    const from = origin.current;
    origin.current = null;
    if (selected == null || !scenes[selected] || from === 'nav' || from === 'header') return;
    const k = keyOf(scenes[selected], selected);
    setOpen((prev) => (prev.has(k) ? prev : new Set(prev).add(k)));
    if (from !== 'header') requestAnimationFrame(() => scrollToScene(selected));
  }, [selected]); // eslint-disable-line react-hooks/exhaustive-deps

  // Track which scenes are on screen (first one below the navigator → "current").
  React.useEffect(() => {
    let raf = 0;
    const measure = () => {
      raf = 0;
      const list = listRef.current;
      const nav = navRef.current;
      if (!list || !nav) return;
      const items = list.children;
      const n = items.length;
      if (!n) return;
      const topLine = nav.getBoundingClientRect().bottom + 4;
      const bottomLine = window.innerHeight - 8;
      let lo = 0;
      let hi = n - 1;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (items[mid].getBoundingClientRect().bottom > topLine) hi = mid; else lo = mid + 1; }
      let last = lo;
      while (last + 1 < n && items[last + 1].getBoundingClientRect().top < bottomLine) last += 1;
      const stuck = nav.getBoundingClientRect().top <= (parseFloat(getComputedStyle(nav).top) || 0) + 1
        && list.getBoundingClientRect().top < topLine;
      const listGone = items[n - 1].getBoundingClientRect().bottom < topLine || items[0].getBoundingClientRect().top > bottomLine;
      setWhere((w) => {
        const next = listGone ? { first: null, last: null, stuck } : { first: lo, last, stuck };
        return w.first === next.first && w.last === next.last && w.stuck === next.stuck ? w : next;
      });
    };
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(measure); };
    measure();
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    return () => { window.removeEventListener('scroll', onScroll); window.removeEventListener('resize', onScroll); cancelAnimationFrame(raf); };
  }, [scenes.length, open]);

  const toggle = (k) => setOpen((prev) => { const next = new Set(prev); if (next.has(k)) next.delete(k); else next.add(k); return next; });
  const mutate = (fn) => { setDirty(true); setScenes(fn(scenes)); };
  const edit = (i, key, value) => mutate((list) => list.map((s, idx) => (idx === i ? { ...s, [key]: value } : s)));
  const move = (i, delta) => {
    mutate((list) => { const next = [...list]; const [s] = next.splice(i, 1); next.splice(i + delta, 0, s); return next; });
    onSelect(i + delta);
  };
  const add = () => {
    const i = scenes.length;
    mutate((list) => [...list, { visual_prompt: '', narration: '', duration: 5 }]);
    setOpen((prev) => new Set(prev).add(`new-${i}`));
    onSelect(i);
  };

  let cursor = 0;
  const starts = scenes.map((s) => { const at = cursor; cursor += Number(s.duration || 0); return at; });
  const failed = scenes.filter((s) => sceneState(s) === 'failed').length;
  const timed = scenes.filter((s) => sceneState(s) === 'done' && s.clip_gen_seconds != null);
  const avgGen = timed.length ? timed.reduce((t, s) => t + s.clip_gen_seconds, 0) / timed.length : 0;

  if (!scenes.length) {
    const o = project.options || {};
    const autoMusic = o.music_mode === 'generate' && !o.music_file && project.music_model;
    const hint = autoMusic && o.music_style === 'song'
      ? t('sb.noStoryboardHintAutoSong', { model: project.music_model })
      : autoMusic
        ? t('sb.noStoryboardHintAutoMusic', { model: project.music_model })
        : t('sb.noStoryboardHint');
    return (
      <Empty icon="layers" title={t('sb.noStoryboard')}>
        <span>{hint}</span>
        <Button className="primary" icon="sparkles" loading={checkingPrompt} disabled={busy} onClick={onPlan} style={{ marginTop: 8 }}>
          {checkingPrompt ? t('fixer.checking') : t('sb.planCta')}
        </Button>
      </Empty>
    );
  }

  return (
    <div>
      <div className="row between" style={{ marginBottom: 12 }}>
        <div className="small muted">
          <b style={{ color: 'var(--text)' }}>{t('sb.sceneCount', { n: scenes.length })}</b> · {fmtDuration(totalSeconds(scenes), t)}
          {failed > 0 && <span style={{ color: 'var(--bad)' }}> · {t('sb.failedCount', { n: failed })}</span>}
          {timed.length > 0 && <span> · {t('sb.avgPerClip', { time: fmtClock(avgGen) })}</span>}
        </div>
        <div className="row">
          <button className="btn ghost sm" onClick={() => setOpen(allOpen ? new Set() : new Set(scenes.map(keyOf)))}>
            {allOpen ? t('sb.collapseAll') : t('sb.expandAll')}
          </button>
          <Button className="sm" icon="sparkles" loading={checkingPrompt} disabled={busy} onClick={onPlan}>
            {checkingPrompt ? t('fixer.checking') : t('sb.replanCta')}
          </Button>
        </div>
      </div>

      <BibleCard project={project} busy={busy} run={run} />
      <datalist id="sav-locations">{locationNames(project.options.bible_locations).map((n) => <option key={n} value={n} />)}</datalist>
      <SceneNav navRef={navRef} scenes={scenes} starts={starts} selected={selected} current={where.first}
        view={where.first != null ? [where.first, where.last] : null} stuck={where.stuck} onJump={jump} />

      <div className="scenes" ref={listRef}>
        {scenes.map((s, i) => (
          <SceneCard key={keyOf(s, i)} scene={s} index={i} count={scenes.length} start={starts[i]} project={project}
            open={open.has(keyOf(s, i))} selected={selected === i} busy={busy} liveJob={liveJob} dirty={dirty}
            onToggle={() => { toggle(keyOf(s, i)); if (selected !== i) { origin.current = 'header'; onSelect(i); } }}
            onChange={(key, value) => edit(i, key, value)}
            onMove={(delta) => move(i, delta)}
            onRemove={() => { mutate((list) => list.filter((_, idx) => idx !== i)); onSelect(null); }}
            onRegenerate={() => onRegenerate(i)} />
        ))}
      </div>

      <div className="row" style={{ marginTop: 12 }}>
        <Button icon="plus" disabled={busy} onClick={add}>{t('sb.addScene')}</Button>
        {busy && <span className="faint small">{t('sb.lockedWhileBusy')}</span>}
      </div>

      {dirty && (
        <div className="save-bar">
          <span className="row"><Icon name="edit" /> {t('sb.unsaved')} <span className="kbd">⌘/Ctrl + S</span></span>
          <div className="row">
            <button className="btn ghost" onClick={onReset}>{t('action.discard')}</button>
            <Button className="primary" icon="check" loading={saving} disabled={busy} onClick={onSave}>{t('sb.saveStoryboard')}</Button>
          </div>
        </div>
      )}
    </div>
  );
}
