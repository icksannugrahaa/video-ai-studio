import React from 'react';
import Icon from './Icon.jsx';
import { useT, useI18n } from '../i18n.jsx';

/* ---------- formatting ---------- */
export function fmtDuration(seconds, t) {
  const tr = t || ((k) => k);
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s} ${tr('time.seconds')}`;
  const m = Math.floor(s / 60);
  const rest = s % 60;
  if (m < 60) return rest ? `${m}:${String(rest).padStart(2, '0')} ${tr('time.minutes')}` : `${m} ${tr('time.minutes')}`;
  return `${Math.floor(m / 60)} ${tr('time.hourShort')} ${m % 60} ${tr('time.minutes')}`;
}

export function fmtClock(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

export function timeAgo(epochSeconds, t, locale) {
  if (!epochSeconds) return '';
  const tr = t || ((k, p) => (p && p.n != null ? k : k));
  const diff = Math.max(0, Date.now() / 1000 - epochSeconds);
  if (diff < 60) return tr('time.now');
  if (diff < 3600) return tr('time.minutesAgo', { n: Math.floor(diff / 60) });
  if (diff < 86400) return tr('time.hoursAgo', { n: Math.floor(diff / 3600) });
  if (diff < 86400 * 30) return tr('time.daysAgo', { n: Math.floor(diff / 86400) });
  return new Date(epochSeconds * 1000).toLocaleDateString(locale || 'id-ID');
}

/** Locale-aware helpers bound to the current language. */
export function useFmt() {
  const { t, lang } = useI18n();
  return React.useMemo(() => ({
    duration: (s) => fmtDuration(s, t),
    clock: fmtClock,
    ago: (epoch) => timeAgo(epoch, t, lang === 'en' ? 'en-US' : 'id-ID'),
  }), [t, lang]);
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
}

/* ---------- status vocab ---------- */
const STATUS = {
  draft: ['status.draft', ''],
  planned: ['status.planned', 'accent'],
  rendering: ['status.rendering', 'warn live'],
  done: ['status.done', 'ok'],
  error: ['status.error', 'bad'],
  queued: ['status.queued', 'warn live'],
  running: ['status.running', 'info live'],
  succeeded: ['status.succeeded', 'ok'],
  failed: ['status.failed', 'bad'],
  canceled: ['status.canceled', ''],
  pending: ['status.pending', ''],
  stale: ['status.stale', 'warn'],
};

export function StatusBadge({ status, label }) {
  const t = useT();
  const [key, tone] = STATUS[status] || [null, ''];
  return <span className={`badge ${tone}`}><span className="dot" />{label || (key ? t(key) : status)}</span>;
}

/* ---------- small controls ---------- */
export function RatioIcon({ aspect, size = 14 }) {
  const [w, h] = (aspect || '9:16').split(':').map(Number);
  const scale = size / Math.max(w, h);
  return <span className="ratio" style={{ width: Math.round(w * scale), height: Math.round(h * scale) }} />;
}

export function Button({ icon, loading, children, className = '', ...rest }) {
  return (
    <button className={`btn ${className}`} disabled={loading || rest.disabled} {...rest}>
      {loading ? <Icon name="loader" className="spin" /> : icon && <Icon name={icon} />}
      {children}
    </button>
  );
}

export function Switch({ checked, onChange, label, hint, disabled }) {
  return (
    <label className="switch">
      <input type="checkbox" checked={Boolean(checked)} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="track" />
      <span className="label"><strong>{label}</strong>{hint && <span>{hint}</span>}</span>
    </label>
  );
}

export function Ring({ value, size = 52, stroke = 5 }) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(1, value || 0));
  return (
    <div className="ring" style={{ width: size, height: size }}>
      <svg width={size} height={size}>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--surface-3)" strokeWidth={stroke} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--accent)" strokeWidth={stroke}
          strokeLinecap="round" strokeDasharray={c} strokeDashoffset={c * (1 - pct)} />
      </svg>
      <span className="val">{Math.round(pct * 100)}%</span>
    </div>
  );
}

export function Alert({ tone = 'info', children }) {
  const icon = tone === 'bad' ? 'alert' : tone === 'warn' ? 'alert' : 'info';
  return <div className={`alert ${tone}`}><Icon name={icon} /><div>{children}</div></div>;
}

export function Empty({ icon = 'film', title, children }) {
  return (
    <div className="empty">
      <Icon name={icon} size={34} strokeWidth={1.5} />
      {title && <strong style={{ color: 'var(--text)' }}>{title}</strong>}
      {children}
    </div>
  );
}

export function CopyButton({ text, label, className = 'sm' }) {
  const t = useT();
  const [done, setDone] = React.useState(false);
  return (
    <Button className={className} icon={done ? 'check' : 'copy'} disabled={!text}
      onClick={async () => { await copyText(text); setDone(true); setTimeout(() => setDone(false), 1800); }}>
      {done ? t('action.copied') : (label || t('action.copy'))}
    </Button>
  );
}

export function Dropzone({ accept, onFile, children, disabled }) {
  const [over, setOver] = React.useState(false);
  const input = React.useRef(null);
  return (
    <div className={`dropzone${over ? ' over' : ''}`} role="button" tabIndex={0}
      onClick={() => !disabled && input.current?.click()}
      onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && input.current?.click()}
      onDragOver={(e) => { e.preventDefault(); setOver(true); }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files[0]; if (f && !disabled) onFile(f); }}>
      <Icon name="upload" size={22} />
      {children}
      <input ref={input} type="file" accept={accept} onChange={(e) => { const f = e.target.files[0]; e.target.value = ''; if (f) onFile(f); }} />
    </div>
  );
}

/* ---------- toasts ---------- */
const ToastCtx = React.createContext(() => {});
export const useToast = () => React.useContext(ToastCtx);

export function ToastProvider({ children }) {
  const tr = useT();
  const [items, setItems] = React.useState([]);
  const dismiss = React.useCallback((id) => setItems((list) => list.filter((x) => x.id !== id)), []);
  const push = React.useCallback((message, tone = 'ok') => {
    if (!message) return;
    const id = Math.random().toString(36).slice(2);
    setItems((list) => [...list.slice(-3), { id, message, tone }]);
    setTimeout(() => dismiss(id), tone === 'bad' ? 9000 : 4000);
  }, [dismiss]);
  const icons = { ok: 'check', bad: 'alert', info: 'info' };
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} className={`toast ${t.tone}`}>
            <Icon name={icons[t.tone] || 'info'} />
            <span>{t.message}</span>
            <button className="btn ghost icon sm" aria-label={tr('action.close')} onClick={() => dismiss(t.id)}><Icon name="x" size={14} /></button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

/* ---------- dialogs (confirm / prompt) ---------- */
const DialogCtx = React.createContext(null);
export const useDialog = () => React.useContext(DialogCtx);

function Dialog({ spec, onClose }) {
  const t = useT();
  const [value, setValue] = React.useState(spec.defaultValue || '');
  const ok = React.useRef(null);
  React.useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose(null); };
    window.addEventListener('keydown', onKey);
    if (!spec.input) ok.current?.focus();
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, spec.input]);
  const submit = (e) => { e.preventDefault(); onClose(spec.input ? value : true); };
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose(null)}>
      <form className={`modal${spec.wide ? ' wide' : ''}`} role="dialog" aria-modal="true" onSubmit={submit}>
        <h2>{spec.title}</h2>
        <div className="body">{spec.body}</div>
        {spec.input && (
          <input autoFocus type={spec.input === 'password' ? 'password' : 'text'} value={value}
            placeholder={spec.placeholder} onChange={(e) => setValue(e.target.value)} style={{ marginBottom: 18 }} />
        )}
        {spec.choices ? (
          <div className="actions" style={{ flexWrap: 'wrap' }}>
            <button type="button" className="btn ghost" onClick={() => onClose(null)}>{spec.cancelLabel || t('action.cancel')}</button>
            {spec.choices.map((c, i) => (
              <button key={c.value} ref={i === spec.choices.length - 1 ? ok : undefined} type="button"
                className={`btn ${c.danger ? 'danger' : c.primary ? 'primary' : ''}`} onClick={() => onClose(c.value)}>{c.label}</button>
            ))}
          </div>
        ) : (
          <div className="actions">
            <button type="button" className="btn ghost" onClick={() => onClose(null)}>{spec.cancelLabel || t('action.cancel')}</button>
            <button ref={ok} type="submit" className={`btn ${spec.danger ? 'danger solid' : 'primary'}`}
              disabled={spec.input && !value.trim()}>{spec.confirmLabel || t('common.continue')}</button>
          </div>
        )}
      </form>
    </div>
  );
}

export function DialogProvider({ children }) {
  const [spec, setSpec] = React.useState(null);
  const resolver = React.useRef(null);
  const open = React.useCallback((s) => new Promise((resolve) => { resolver.current = resolve; setSpec(s); }), []);
  const close = React.useCallback((result) => { resolver.current?.(result); resolver.current = null; setSpec(null); }, []);
  const api = React.useMemo(() => ({
    confirm: (s) => open(s).then(Boolean),
    prompt: (s) => open({ ...s, input: s.input || 'text' }),
    // choices: [{ value, label, primary?, danger? }] → the chosen value, or null when cancelled
    choose: (s) => open(s),
  }), [open]);
  return (
    <DialogCtx.Provider value={api}>
      {children}
      {spec && <Dialog spec={spec} onClose={close} />}
    </DialogCtx.Provider>
  );
}
