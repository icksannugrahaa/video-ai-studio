import React from 'react';
import { fmtClock } from '../kit.jsx';
import { SCENE_LABEL, sceneState } from './shared.js';
import { useT } from '../../i18n.jsx';

// Tick step (seconds) so a track shows about 4–6 time labels, whatever the length.
const STEPS = [5, 10, 15, 30, 60, 120, 300, 600];
const tickStep = (total) => STEPS.find((s) => total / s <= 6) || 1200;

/**
 * One thin bar for the whole video: a segment per scene, its width set by the scene's
 * duration and its colour by the clip state. It stays readable at 100+ scenes because
 * it never shows numbers; hovering or dragging shows which scene is under the pointer,
 * and releasing jumps there. ``view`` = [first, last] scene visible in the list.
 */
export default function SceneTrack({ scenes, selected, current, view, onPick, compact = false }) {
  const t = useT();
  const ref = React.useRef(null);
  const dragging = React.useRef(false);
  const [hover, setHover] = React.useState(null);

  const durs = scenes.map((s) => Math.max(0.5, Number(s.duration) || 0));
  const total = durs.reduce((a, b) => a + b, 0) || 1;
  const starts = [];
  durs.reduce((at, d) => { starts.push(at); return at + d; }, 0);
  const pct = (sec) => `${(sec / total) * 100}%`;

  const indexAt = (clientX) => {
    const box = ref.current.getBoundingClientRect();
    const x = Math.min(Math.max((clientX - box.left) / box.width, 0), 0.9999) * total;
    const i = starts.findIndex((s, k) => x < s + durs[k]);
    return i < 0 ? scenes.length - 1 : i;
  };
  const focusIdx = selected ?? current ?? 0;
  const onKey = (e) => {
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1, PageUp: -10, PageDown: 10 }[e.key];
    let next = null;
    if (step) next = Math.min(scenes.length - 1, Math.max(0, focusIdx + step));
    if (e.key === 'Home') next = 0;
    if (e.key === 'End') next = scenes.length - 1;
    if (next != null) { e.preventDefault(); onPick(next); }
  };

  const tip = hover != null ? hover : null;
  const tipScene = tip != null ? scenes[tip] : null;
  const step = tickStep(total);
  const ticks = [];
  for (let s = 0; s < total * 0.88; s += step) ticks.push(s);
  const dense = scenes.length > 60;

  return (
    <div className={`trk${compact ? ' compact' : ''}`}>
      <div ref={ref} className={`trk-bar${dense ? ' dense' : ''}`} role="slider" tabIndex={0}
        aria-label={t('sb.timelineAria')} aria-valuemin={1} aria-valuemax={scenes.length} aria-valuenow={focusIdx + 1}
        aria-valuetext={t('sb.sceneN', { n: focusIdx + 1 })}
        onKeyDown={onKey}
        onPointerDown={(e) => { dragging.current = true; e.currentTarget.setPointerCapture?.(e.pointerId); setHover(indexAt(e.clientX)); }}
        onPointerMove={(e) => setHover(indexAt(e.clientX))}
        onPointerUp={(e) => { if (dragging.current) { dragging.current = false; onPick(indexAt(e.clientX)); } setHover(e.pointerType === 'mouse' ? indexAt(e.clientX) : null); }}
        onPointerCancel={() => { dragging.current = false; setHover(null); }}
        onPointerLeave={() => { if (!dragging.current) setHover(null); }}>
        {view && view[0] != null && (
          <span className="trk-view" style={{ left: pct(starts[view[0]]), width: pct(starts[view[1]] + durs[view[1]] - starts[view[0]]) }} />
        )}
        {scenes.map((s, i) => (
          <span key={s.id || `new-${i}`} style={{ width: pct(durs[i]) }}
            className={`trk-seg ${sceneState(s)}${i === selected ? ' sel' : ''}${i === current ? ' cur' : ''}${i === hover ? ' hov' : ''}`}>
            <i />
          </span>
        ))}
        {tipScene && (
          <span className={`trk-tip ${sceneState(tipScene)}`} style={{ '--x': pct(starts[tip] + durs[tip] / 2) }}>
            <b>{t('sb.sceneN', { n: tip + 1 })}</b>
            <span className="mono">{fmtClock(starts[tip])}–{fmtClock(starts[tip] + durs[tip])}</span>
            <span className="st">{t(SCENE_LABEL[sceneState(tipScene)])}</span>
            {!compact && tipScene.narration && <span className="nar">{tipScene.narration}</span>}
          </span>
        )}
      </div>
      {!compact && (
        <div className="trk-ticks mono" aria-hidden="true">
          {ticks.map((s) => <span key={s} style={{ left: pct(s) }}>{fmtClock(s)}</span>)}
          <span className="end">{fmtClock(total)}</span>
        </div>
      )}
    </div>
  );
}
