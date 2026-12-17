import React from 'react';
import { api } from '../../api.js';
import { Button, RatioIcon, Switch, useDialog, useToast } from '../kit.jsx';
import { markPromptReviewed, reviewAndConfirmPrompt } from '../PromptFixer.jsx';
import { useT } from '../../i18n.jsx';

const LANGUAGES = [['id-ID', 'Indonesia'], ['en-US', 'English (US)'], ['en-GB', 'English (UK)'], ['ms-MY', 'Melayu'],
  ['jv-ID', 'Jawa'], ['su-ID', 'Sunda'], ['ja-JP', '日本語'], ['ko-KR', '한국어'], ['zh-CN', '中文'], ['ar-SA', 'العربية']];

const pick = (p) => ({
  prompt: p.prompt, preset: p.preset, target_seconds: p.target_seconds, language: p.language,
  profile_id: p.profile_id || '', voice: p.options.voice || '', continuity: p.options.continuity,
  burn_subtitles: p.options.burn_subtitles, keep_clip_audio: p.options.keep_clip_audio,
  transition: p.options.transition ?? 0.5, parallel_clips: !!p.options.parallel_clips,
  export_resolution: Number(p.options.export_resolution || 0), enhance_video: !!p.options.enhance_video,
  genre: p.options.genre || 'auto', episodes: p.options.episodes ?? 1,
});
const EXPORT_RES_CHOICES = [
  [0, 'sp.resAuto'],
  [1080, 'sp.res1080'],
  [1440, 'sp.res1440'],
  [2160, 'sp.res2160'],
];
const EPISODE_CHOICES = [[1, 'projects.single'], [0, 'projects.seriesAuto'], [3, 'projects.seriesN'], [5, 'projects.seriesN'], [10, 'projects.seriesN']];

export default function SettingsPanel({ project, profiles, presets, genres = [], busy, run, onDelete }) {
  const t = useT();
  const dialog = useDialog();
  const toast = useToast();
  const [form, setForm] = React.useState(() => pick(project));
  const [saving, setSaving] = React.useState(false);
  const [checking, setChecking] = React.useState(false);
  const saved = pick(project);
  const changed = Object.keys(form).some((k) => String(form[k]) !== String(saved[k]));
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const profile = profiles.find((p) => String(p.id) === String(form.profile_id));
  const genre = genres.find((g) => g.id === form.genre);
  // the season is fixed once episode 1 has its outline; later episodes keep it
  const seasonFixed = (project.options.series_outline?.episodes?.length || 0) > 0;

  async function checkPrompt() {
    if (checking || !form.prompt.trim()) return;
    setChecking(true);
    const res = await reviewAndConfirmPrompt({
      prompt: form.prompt, genre: form.genre, preset: form.preset, target_seconds: form.target_seconds,
      language: form.language, profile_id: form.profile_id || profiles[0]?.id,
      dialog, toast, t, mode: 'manual',
    });
    setChecking(false);
    if (res.action === 'apply') {
      set('prompt')(res.prompt);
      markPromptReviewed(project.id, res.prompt);
      toast(t('fixer.appliedUnsaved'), 'ok');
    } else if (res.action === 'ok') {
      markPromptReviewed(project.id, form.prompt);
    }
  }

  async function save() {
    setSaving(true);
    const result = await run(() => api.patch(`/projects/${project.id}`, {
      prompt: form.prompt, preset: form.preset, language: form.language, target_seconds: Number(form.target_seconds),
      profile_id: form.profile_id ? Number(form.profile_id) : null,
      options: { continuity: form.continuity, burn_subtitles: form.burn_subtitles, keep_clip_audio: form.keep_clip_audio,
        voice: form.voice, transition: Number(form.transition), parallel_clips: form.parallel_clips,
        export_resolution: Number(form.export_resolution), enhance_video: form.enhance_video,
        genre: form.genre, ...(seasonFixed ? {} : { episodes: genre?.series ? Number(form.episodes) : 1 }) },
    }), t('settings.savedProject'));
    if (result) setForm(pick(result));
    setSaving(false);
  }

  return (
    <div className="stack" style={{ gap: 20 }}>
      <div className="stack tight">
        <label className="field"><span>{t('sp.prompt')} <span className="hint">{t('sp.promptHint')}</span></span>
          <textarea rows={3} value={form.prompt} onChange={(e) => set('prompt')(e.target.value)} />
        </label>
        <div className="row between" style={{ flexWrap: 'wrap' }}>
          <span className="faint small">{t('fixer.settingsHint')}</span>
          <Button type="button" className="sm" icon="wand" loading={checking}
            disabled={busy || !form.prompt.trim() || !profiles.length} onClick={checkPrompt}>
            {checking ? t('fixer.checking') : t('fixer.checkBtn')}
          </Button>
        </div>
      </div>

      {genres.length > 0 && (
        <div>
          <div className="opt-label">{t('sp.genre')} <span className="hint faint small">— {t('sp.genreHint')}</span></div>
          <div className="chips">
            {genres.map((g) => (
              <button type="button" key={g.id} className={`chip${form.genre === g.id ? ' active' : ''}`} title={t(`genre.${g.id}.hint`)}
                onClick={() => set('genre')(g.id)}>{t(`genre.${g.id}`)}</button>
            ))}
          </div>
          <p className="faint small" style={{ margin: '8px 0 0' }}>{t(`genre.${form.genre}.hint`)}</p>
        </div>
      )}
      {genre?.series && !seasonFixed && (
        <div>
          <div className="opt-label">{t('sp.format')}</div>
          <div className="chips">
            {EPISODE_CHOICES.map(([n, label]) => (
              <button type="button" key={n} className={`chip${Number(form.episodes) === n ? ' active' : ''}`} onClick={() => set('episodes')(n)}>{t(label, { n })}</button>
            ))}
          </div>
        </div>
      )}

      <div>
        <div className="opt-label">{t('sp.platform')}</div>
        <div className="chips">
          {presets.map((p) => (
            <button type="button" key={p.id} className={`chip${form.preset === p.id ? ' active' : ''}`} onClick={() => set('preset')(p.id)}>
              <RatioIcon aspect={p.aspect} /> {p.label}
            </button>
          ))}
        </div>
      </div>

      <div className="grid">
        <label className="field">{t('sp.targetDuration')}
          <input type="number" min={5} max={3600} value={form.target_seconds} onChange={(e) => set('target_seconds')(e.target.value)} />
        </label>
        <label className="field">{t('sp.narrationLang')}
          <input list="sav-langs" value={form.language} onChange={(e) => set('language')(e.target.value)} />
          <datalist id="sav-langs">{LANGUAGES.map(([code, label]) => <option key={code} value={code}>{label}</option>)}</datalist>
        </label>
        <label className="field">{t('sp.providerProfile')}
          <select value={form.profile_id} onChange={(e) => set('profile_id')(e.target.value)}>
            <option value="">{t('sp.pickProfile')}</option>
            {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          {!profiles.length && <span className="hint"><a href="#/settings">{t('sp.createProfileFirst')}</a></span>}
        </label>
        <label className="field">{t('sp.voice')}
          <input value={form.voice} placeholder={profile?.tts_voice ? t('sp.voiceDefaultNamed', { name: profile.tts_voice }) : t('sp.voiceDefault')}
            onChange={(e) => set('voice')(e.target.value)} />
        </label>
      </div>

      <div>
        <div className="opt-label">{t('sp.transition')}</div>
        <div className="chips">
          {[[0, 'sp.transCut'], [0.5, 'sp.transCross'], [1, 'sp.transSlow']].map(([v, label]) => (
            <button type="button" key={v} className={`chip${Number(form.transition) === v ? ' active' : ''}`} onClick={() => set('transition')(v)}>{t(label)}</button>
          ))}
        </div>
        <p className="faint small" style={{ margin: '8px 0 0' }}>{t('sp.transitionNote')}</p>
      </div>

      <div>
        <div className="opt-label">{t('sp.exportRes')}</div>
        <div className="chips">
          {EXPORT_RES_CHOICES.map(([v, label]) => (
            <button type="button" key={v} className={`chip${Number(form.export_resolution) === v ? ' active' : ''}`}
              onClick={() => set('export_resolution')(v)}>{t(label)}</button>
          ))}
        </div>
        <p className="faint small" style={{ margin: '8px 0 0' }}>{t('sp.exportResHint')}</p>
      </div>

      <div className="stack tight">
        <Switch checked={form.enhance_video} onChange={set('enhance_video')} label={t('sp.enhanceVideo')}
          hint={t('sp.enhanceVideoHint')} />
        <Switch checked={form.continuity} onChange={set('continuity')} label={t('sp.continuity')}
          hint={t('sp.continuityHint')} />
        <Switch checked={form.burn_subtitles} onChange={set('burn_subtitles')} label={t('sp.burnSubtitles')}
          hint={t('sp.burnSubtitlesHint')} />
        <Switch checked={form.keep_clip_audio} onChange={set('keep_clip_audio')} label={t('sp.keepClipAudio')}
          hint={t('sp.keepClipAudioHint')} />
        <Switch checked={form.parallel_clips} onChange={set('parallel_clips')} label={t('sp.parallelClips')}
          hint={t('sp.parallelClipsHint')} />
      </div>

      <div className="row">
        <Button className="primary" icon="check" loading={saving} disabled={!changed || busy} onClick={save}>{t('sp.saveSettings')}</Button>
        {changed && <button className="btn ghost" onClick={() => setForm(pick(project))}>{t('sp.discardChanges')}</button>}
        {busy && <span className="faint small">{t('sp.saveAfterJob')}</span>}
      </div>

      <hr style={{ border: 0, borderTop: '1px solid var(--line)', width: '100%', margin: '4px 0' }} />
      <div className="row between">
        <div className="small"><b>{t('sp.deleteProject')}</b><div className="muted">{t('sp.deleteProjectHint')}</div></div>
        <Button className="danger" icon="trash" disabled={busy} onClick={onDelete}>{t('sp.deleteProject')}</Button>
      </div>
    </div>
  );
}
