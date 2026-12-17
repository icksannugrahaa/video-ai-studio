import React from 'react';
import { api } from '../../api.js';
import Icon from '../Icon.jsx';
import { Button, StatusBadge, Switch, timeAgo, useDialog, useToast } from '../kit.jsx';
import { useT, useI18n } from '../../i18n.jsx';

const VISIBILITY_OPTS = [
  { id: 'draft', icon: 'edit', labelKey: 'publish.visDraft', hintKey: 'publish.visDraftHint' },
  { id: 'private', icon: 'lock', labelKey: 'publish.visPrivate', hintKey: 'publish.visPrivateHint' },
  { id: 'unlisted', icon: 'link', labelKey: 'publish.visUnlisted', hintKey: 'publish.visUnlistedHint' },
  { id: 'public', icon: 'globe', labelKey: 'publish.visPublic', hintKey: 'publish.visPublicHint' },
  { id: 'scheduled', icon: 'calendar', labelKey: 'publish.visScheduled', hintKey: 'publish.visScheduledHint' },
];

function toLocalInput(isoUtc) {
  if (!isoUtc) return '';
  const d = new Date(isoUtc);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fromLocalInput(localVal) {
  if (!localVal) return '';
  const d = new Date(localVal);
  if (Number.isNaN(d.getTime())) return '';
  return d.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function ytStatusTone(status) {
  if (status === 'published') return 'done';
  if (status === 'uploading' || status === 'processing') return 'rendering';
  if (status === 'scheduled' || status === 'unlisted') return 'planned';
  if (status === 'failed') return 'failed';
  return 'draft';
}

export function ytStatusLabel(status, t) {
  const key = `publish.status.${status || 'draft'}`;
  return t(key);
}

export default function PublishPanel({ project, busy, setOption, onRefreshProject }) {
  const t = useT();
  const { lang } = useI18n();
  const toast = useToast();
  const dialog = useDialog();

  const [data, setData] = React.useState(null);
  const [selectedPostId, setSelectedPostId] = React.useState(null);
  const [accountId, setAccountId] = React.useState('');
  const [form, setForm] = React.useState(null);
  const [tagInput, setTagInput] = React.useState('');
  const [showAdvanced, setShowAdvanced] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [uploading, setUploading] = React.useState(false);
  const [syncing, setSyncing] = React.useState(false);
  const [aiLoading, setAiLoading] = React.useState(false);
  const [thumbBusy, setThumbBusy] = React.useState(false);
  const [enhanceRes, setEnhanceRes] = React.useState(() => Number(project.options?.export_resolution || 1440));
  const [enhancing, setEnhancing] = React.useState(false);
  const thumbInputRef = React.useRef(null);

  const buildDefaultForm = React.useCallback((res) => {
    const def = res.defaults || {};
    const langCode = (project.language || 'id-ID').split('-')[0].toLowerCase() || 'id';
    return {
      title: (project.title || '').slice(0, 100),
      description: '',
      tags: [],
      category_id: def.category_id || '27',
      privacy_status: def.privacy_status || 'private',
      publish_at: '',
      made_for_kids: Boolean(def.made_for_kids),
      contains_synthetic_media: def.contains_synthetic_media !== false,
      license: 'youtube',
      embeddable: true,
      public_stats_viewable: true,
      notify_subscribers: def.notify_subscribers !== false,
      default_language: def.default_language || langCode,
      default_audio_language: def.default_language || langCode,
      playlist_id: '',
      playlist_title: '',
      upload_captions: def.upload_captions !== false,
      caption_language: def.default_language || langCode,
      thumbnail_mode: def.thumbnail_mode || 'auto',
      thumbnail_time: 2.0,
      thumbnail_file: '',
      is_short: Boolean(res.is_short_recommended),
    };
  }, [project.language, project.title]);

  const applyPostToForm = React.useCallback((post, res) => {
    const base = buildDefaultForm(res);
    if (post) {
      setSelectedPostId(post.id);
      setAccountId(post.account_id ? String(post.account_id) : String(res.accounts?.[0]?.id || ''));
      setForm({ ...base, ...(post.payload || {}) });
    } else {
      setSelectedPostId(null);
      setAccountId(String(res.accounts?.[0]?.id || ''));
      setForm(base);
    }
  }, [buildDefaultForm]);

  const load = React.useCallback((keepSelectedId = null) => api.get(`/projects/${project.id}/publish`).then((res) => {
    setData(res);
    const wanted = keepSelectedId
      ? res.posts.find((p) => p.id === keepSelectedId)
      : res.posts[0];
    applyPostToForm(wanted || null, res);
  }).catch((e) => toast(e.message, 'bad')), [project.id, applyPostToForm, toast]);

  React.useEffect(() => { load(); }, [project.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Refresh panel automatically when a publish job finishes.
  const prevBusyRef = React.useRef(busy);
  React.useEffect(() => {
    if (prevBusyRef.current && !busy) load(selectedPostId);
    prevBusyRef.current = busy;
  }, [busy, load, selectedPostId]);

  // Auto-poll YouTube Studio while a video is still in "processing" state so it flips to Published automatically.
  const activeStatus = (data?.posts || []).find((p) => p.id === selectedPostId)?.status;
  const activeExtId = (data?.posts || []).find((p) => p.id === selectedPostId)?.external_id;
  React.useEffect(() => {
    if (activeStatus !== 'processing' || !selectedPostId || !activeExtId) return undefined;
    const timer = setInterval(() => {
      if (document.hidden) return;
      api.post(`/publish/posts/${selectedPostId}/sync`).then((updated) => {
        if (updated?.status && updated.status !== 'processing') {
          load(updated.id);
          if (onRefreshProject) onRefreshProject();
        }
      }).catch(() => {});
    }, 10000);
    return () => clearInterval(timer);
  }, [activeStatus, selectedPostId, activeExtId, load, onRefreshProject]);

  if (!data || !form) {
    return <div className="empty"><Icon name="loader" size={24} className="spin" /></div>;
  }

  const posts = data.posts || [];
  const activePost = posts.find((p) => p.id === selectedPostId) || null;
  const isUploaded = Boolean(activePost?.external_id);
  const accounts = data.accounts || [];
  const currentAccount = accounts.find((a) => String(a.id) === String(accountId)) || accounts[0] || null;
  const playlists = currentAccount?.meta?.playlists || [];
  const categories = data.categories || [];
  const remote = activePost?.remote || {};

  const setField = (key, val) => setForm((f) => ({ ...f, [key]: val }));

  function addTagsFromText(raw) {
    const parts = raw.split(/[,;\n]+/).map((s) => s.trim().replace(/^#+/, '')).filter(Boolean);
    if (!parts.length) return;
    const seen = new Set((form.tags || []).map((x) => x.toLowerCase()));
    const next = [...(form.tags || [])];
    for (const p of parts) {
      if (!seen.has(p.toLowerCase())) {
        seen.add(p.toLowerCase());
        next.push(p.slice(0, 60));
      }
    }
    setField('tags', next);
    setTagInput('');
  }

  function removeTag(tag) {
    setField('tags', (form.tags || []).filter((x) => x !== tag));
  }

  async function saveDraft() {
    setSaving(true);
    try {
      const saved = await api.post(`/projects/${project.id}/publish/draft`, {
        post_id: activePost && !isUploaded ? activePost.id : undefined,
        account_id: accountId ? Number(accountId) : null,
        platform: 'youtube',
        payload: form,
      });
      toast(t('publish.draftSaved'), 'ok');
      await load(saved.id);
      if (onRefreshProject) onRefreshProject();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSaving(false);
    }
  }

  async function fillWithAi() {
    setAiLoading(true);
    try {
      const res = await api.post(`/projects/${project.id}/publish/ai-metadata`);
      setForm((f) => ({
        ...f,
        title: res.title || f.title,
        description: res.description || f.description,
        tags: Array.isArray(res.tags) && res.tags.length ? res.tags : f.tags,
        category_id: res.category_id || f.category_id,
        made_for_kids: typeof res.made_for_kids === 'boolean' ? res.made_for_kids : f.made_for_kids,
      }));
      toast(t('publish.aiFilled'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setAiLoading(false);
    }
  }

  async function extractThumb() {
    setThumbBusy(true);
    try {
      const res = await api.post(`/projects/${project.id}/publish/thumbnail-frame`, {
        seconds: Number(form.thumbnail_time || 0),
      });
      setForm((f) => ({ ...f, thumbnail_mode: 'custom', thumbnail_file: res.thumbnail_file }));
      toast(t('publish.thumbExtracted'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setThumbBusy(false);
    }
  }

  async function uploadThumbFile(e) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setThumbBusy(true);
    try {
      const res = await api.upload(`/projects/${project.id}/publish/thumbnail`, file);
      setForm((f) => ({ ...f, thumbnail_mode: 'custom', thumbnail_file: res.thumbnail_file }));
      toast(t('publish.thumbUploaded'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setThumbBusy(false);
    }
  }

  async function uploadToYouTube({ forceNew = false } = {}) {
    if (!data.has_final) { toast(t('publish.needFinal'), 'warn'); return; }
    if (!currentAccount) { toast(t('publish.needChannel'), 'warn'); return; }
    if (form.privacy_status === 'scheduled' && !form.publish_at) {
      toast(t('publish.needScheduleTime'), 'warn');
      return;
    }
    const targetPrivacy = form.privacy_status === 'draft' ? 'private' : form.privacy_status;
    if (targetPrivacy === 'public') {
      const ok = await dialog.confirm({
        title: t('publish.confirmPublicTitle'),
        body: t('publish.confirmPublicBody', { channel: currentAccount.name }),
        confirmLabel: t('publish.publishNow'),
      });
      if (!ok) return;
    }
    setUploading(true);
    try {
      const res = await api.post(`/projects/${project.id}/publish/youtube`, {
        post_id: (!forceNew && activePost && !isUploaded) ? activePost.id : undefined,
        account_id: currentAccount.id,
        payload: { ...form, privacy_status: targetPrivacy },
      });
      toast(t('publish.uploadQueued'), 'ok');
      await load(res.post?.id);
      if (onRefreshProject) onRefreshProject();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setUploading(false);
    }
  }

  async function syncRemote() {
    if (!activePost?.id) return;
    setSyncing(true);
    try {
      const updated = await api.post(`/publish/posts/${activePost.id}/sync`);
      toast(t('publish.syncedOk'), 'ok');
      await load(updated.id);
      if (onRefreshProject) onRefreshProject();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSyncing(false);
    }
  }

  async function updateRemote(overridePayload = null, reuploadThumb = false) {
    if (!activePost?.id) return;
    setSaving(true);
    try {
      const updated = await api.patch(`/publish/posts/${activePost.id}/remote`, {
        payload: overridePayload ? { ...form, ...overridePayload } : form,
        reupload_thumbnail: reuploadThumb,
      });
      toast(t('publish.remoteUpdated'), 'ok');
      await load(updated.id);
      if (onRefreshProject) onRefreshProject();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSaving(false);
    }
  }

  async function deletePost(post) {
    if (!(await dialog.confirm({
      title: t('publish.deletePostTitle'),
      body: t('publish.deletePostBody'),
      confirmLabel: t('action.delete'),
      danger: true,
    }))) return;
    try {
      await api.del(`/publish/posts/${post.id}`);
      toast(t('publish.postDeleted'), 'ok');
      await load();
      if (onRefreshProject) onRefreshProject();
    } catch (err) {
      toast(err.message, 'bad');
    }
  }

  async function enhanceFinalVideo() {
    setEnhancing(true);
    try {
      await api.post(`/projects/${project.id}/compose`, {
        export_resolution: Number(enhanceRes),
        enhance_video: true,
      });
      toast(t('publish.enhanceQueued', { res: `${enhanceRes}p` }), 'ok');
      if (onRefreshProject) onRefreshProject();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setEnhancing(false);
    }
  }

  const thumbName = form.thumbnail_file ? form.thumbnail_file.split('/').pop() : '';
  const thumbUrl = thumbName ? `/api/projects/${project.id}/publish/thumb/${encodeURIComponent(thumbName)}` : '';
  const tagsCharLen = (form.tags || []).join(',').length;

  return (
    <div className="stack">
      {/* Status Banner for Uploaded / Active Post */}
      {data?.has_final && (
        <div className="card" style={{ padding: '14px 16px' }}>
          <div className="row between" style={{ gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
            <div className="stack tight" style={{ gap: 4 }}>
              <div className="row" style={{ gap: 8 }}>
                <Icon name="wand" size={16} />
                <strong>{t('publish.enhanceTitle')}</strong>
                {data.final_resolution && <span className="badge">{data.final_resolution}</span>}
              </div>
              <span className="faint small">{t('publish.enhanceHint')}</span>
            </div>
            <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
              <div className="chips">
                {[[720, '720p'], [1080, '1080p HD'], [1440, '1440p 2K'], [2160, '4K']].map(([val, lbl]) => (
                  <button type="button" key={val}
                    className={`chip${Number(enhanceRes) === val ? ' active' : ''}`}
                    onClick={() => setEnhanceRes(val)}>{lbl}</button>
                ))}
              </div>
              <Button type="button" className="sm primary" icon="wand" loading={enhancing}
                disabled={busy || enhancing} onClick={enhanceFinalVideo}>
                {t('publish.enhanceBtn', { res: `${enhanceRes}p` })}
              </Button>
            </div>
          </div>
        </div>
      )}

      {activePost && (
        <div className="yt-status-card">
          <div className="row between" style={{ gap: 10 }}>
            <div className="row" style={{ gap: 8 }}>
              <Icon name="youtube" size={18} style={{ color: 'var(--bad)' }} />
              <strong>{isUploaded ? t('publish.studioStatus') : t('publish.localDraftTitle')}</strong>
              <StatusBadge status={ytStatusTone(activePost.status)} label={ytStatusLabel(activePost.status, t)} />
              {remote.processingStatus && remote.processingStatus !== 'succeeded' && (
                <span className="badge">{remote.processingStatus}</span>
              )}
            </div>
            <div className="row" style={{ gap: 6 }}>
              {isUploaded && (
                <>
                  <Button className="sm" icon="refresh" loading={syncing} onClick={syncRemote}>{t('publish.syncStatus')}</Button>
                  {activePost.external_url && (
                    <a className="btn sm" href={activePost.external_url} target="_blank" rel="noreferrer">
                      <Icon name="external" size={13} /> YouTube
                    </a>
                  )}
                  {activePost.studio_url && (
                    <a className="btn sm" href={activePost.studio_url} target="_blank" rel="noreferrer">
                      <Icon name="sliders" size={13} /> Studio
                    </a>
                  )}
                </>
              )}
            </div>
          </div>

          {isUploaded && (
            <div className="row between" style={{ marginTop: 10, paddingTop: 10, borderTop: '1px solid var(--line)' }}>
              <div className="kv">
                <span>ID <code>{activePost.external_id}</code></span>
                <span><Icon name="eye" size={12} style={{ verticalAlign: -1 }} /> <b>{remote.viewCount ?? 0}</b></span>
                <span><Icon name="chart" size={12} style={{ verticalAlign: -1 }} /> <b>{remote.likeCount ?? 0}</b> like · <b>{remote.commentCount ?? 0}</b> komentar</span>
                {remote.publishAt && <span><Icon name="calendar" size={12} style={{ verticalAlign: -1 }} /> {new Date(remote.publishAt).toLocaleString(lang === 'en' ? 'en-US' : 'id-ID')}</span>}
                {activePost.last_synced_at && <span className="faint">{t('publish.syncedAgo', { when: timeAgo(activePost.last_synced_at, t, lang === 'en' ? 'en-US' : 'id-ID') })}</span>}
              </div>
              <div className="row" style={{ gap: 6 }}>
                {activePost.status !== 'published' && remote.privacyStatus !== 'public' ? (
                  <Button className="sm primary" icon="globe" loading={saving}
                    onClick={() => updateRemote({ privacy_status: 'public', publish_at: '' })}>
                    {t('publish.makePublic')}
                  </Button>
                ) : (
                  <Button className="sm" icon="lock" loading={saving}
                    onClick={() => updateRemote({ privacy_status: 'private', publish_at: '' })}>
                    {t('publish.makePrivate')}
                  </Button>
                )}
              </div>
            </div>
          )}

          {activePost.error && (
            <div className="alert bad" style={{ marginTop: 10 }}><Icon name="alert" /><div>{activePost.error}</div></div>
          )}
          {Array.isArray(remote.warnings) && remote.warnings.length > 0 && (
            <div className="alert warn" style={{ marginTop: 10 }}>
              <Icon name="alert" />
              <div>{remote.warnings.join(' · ')}</div>
            </div>
          )}
        </div>
      )}

      {/* Channel selector + Auto-post on render */}
      {accounts.length === 0 ? (
        <div className="alert warn">
          <Icon name="youtube" />
          <div className="grow">
            <strong>{t('publish.noChannelLinked')}</strong>
            <div className="small">{t('publish.noChannelLinkedHint')}</div>
          </div>
          <a className="btn primary sm" href="#/settings?tab=publish">{t('publish.openSettings')}</a>
        </div>
      ) : (
        <div className="grid">
          <label className="field">
            {t('publish.targetChannel')}
            <select value={accountId} onChange={(e) => setAccountId(e.target.value)} disabled={isUploaded}>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}{a.handle ? ` (${a.handle})` : ''}{a.is_default ? ` ★` : ''}
                </option>
              ))}
            </select>
          </label>
          <div style={{ display: 'flex', alignItems: 'center' }}>
            <Switch
              checked={Boolean((project.options || {}).auto_post_youtube)}
              label={t('publish.autoPostToggle')}
              hint={t('publish.autoPostToggleHint')}
              onChange={(v) => setOption('auto_post_youtube', v)}
            />
          </div>
        </div>
      )}

      {/* Title + AI SEO Auto-Fill */}
      <div className="row between">
        <h3>{t('publish.detailsSection')}</h3>
        <Button className="sm" icon="sparkles" loading={aiLoading} disabled={!project.profile_id} onClick={fillWithAi}>
          {t('publish.aiFillBtn')}
        </Button>
      </div>

      <label className="field">
        <span className="row between">
          <span>{t('publish.videoTitle')}</span>
          <span className="hint">{(form.title || '').length}/100</span>
        </span>
        <input maxLength={100} value={form.title || ''} placeholder={project.title || t('publish.titlePlaceholder')}
          onChange={(e) => setField('title', e.target.value)} />
      </label>

      <label className="field">
        <span className="row between">
          <span>{t('publish.description')}</span>
          <span className="hint">{(form.description || '').length}/5000</span>
        </span>
        <textarea rows={5} maxLength={5000} value={form.description || ''}
          placeholder={t('publish.descriptionPlaceholder')}
          onChange={(e) => setField('description', e.target.value)} />
      </label>

      {/* Tags */}
      <div className="field">
        <span className="row between">
          <span>{t('publish.tags')}</span>
          <span className="hint">{tagsCharLen}/500</span>
        </span>
        <div className="row">
          <input className="grow" value={tagInput} placeholder={t('publish.tagsPlaceholder')}
            onChange={(e) => setTagInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ',') {
                e.preventDefault();
                addTagsFromText(tagInput);
              }
            }}
            onBlur={() => tagInput.trim() && addTagsFromText(tagInput)} />
          <Button type="button" className="sm" icon="plus" onClick={() => addTagsFromText(tagInput)}>
            {t('publish.addTag')}
          </Button>
        </div>
        {(form.tags || []).length > 0 && (
          <div className="tag-list">
            {form.tags.map((tag) => (
              <span key={tag} className="tag-chip">
                #{tag}
                <button type="button" onClick={() => removeTag(tag)} aria-label={`Remove ${tag}`}>×</button>
              </span>
            ))}
          </div>
        )}
      </div>

      {/* Thumbnail Studio */}
      <div className="stack tight" style={{ borderTop: '1px solid var(--line)', paddingTop: 14 }}>
        <h3>{t('publish.thumbnailSection')}</h3>
        <div className="chips">
          {[
            ['auto', t('publish.thumbAuto')],
            ['custom', t('publish.thumbCustom')],
            ['none', t('publish.thumbNone')],
          ].map(([id, label]) => (
            <button key={id} type="button" className={`chip${form.thumbnail_mode === id ? ' active' : ''}`}
              onClick={() => setField('thumbnail_mode', id)}>{label}</button>
          ))}
        </div>

        {form.thumbnail_mode !== 'none' && (
          <div className="thumb-studio">
            <div className="thumb-preview">
              {thumbUrl
                ? <img src={`${thumbUrl}?t=${encodeURIComponent(form.thumbnail_file)}`} alt="Thumbnail" />
                : <div className="faint small"><Icon name="image" size={22} /><div>{t('publish.thumbEmpty')}</div></div>}
            </div>
            <div className="stack tight grow">
              <div className="row">
                <label className="field" style={{ maxWidth: 130 }}>
                  {t('publish.frameSecond')}
                  <input type="number" min={0} step={0.5} value={form.thumbnail_time ?? 2}
                    onChange={(e) => setField('thumbnail_time', Number(e.target.value))} />
                </label>
                <Button type="button" className="sm" icon="image" loading={thumbBusy} disabled={!data.has_final}
                  onClick={extractThumb} style={{ alignSelf: 'flex-end' }}>
                  {t('publish.extractFrame')}
                </Button>
                <input ref={thumbInputRef} type="file" accept="image/png,image/jpeg,image/webp"
                  style={{ display: 'none' }} onChange={uploadThumbFile} />
                <Button type="button" className="sm" icon="upload" loading={thumbBusy}
                  onClick={() => thumbInputRef.current?.click()} style={{ alignSelf: 'flex-end' }}>
                  {t('publish.uploadThumb')}
                </Button>
              </div>
              <span className="faint small">{t('publish.thumbHint')}</span>
            </div>
          </div>
        )}
      </div>

      {/* Visibility & Schedule (YouTube Studio style) */}
      <div className="stack tight" style={{ borderTop: '1px solid var(--line)', paddingTop: 14 }}>
        <h3>{t('publish.visibilitySection')}</h3>
        <div className="vis-grid">
          {VISIBILITY_OPTS.map((opt) => (
            <button key={opt.id} type="button"
              className={`vis-card${form.privacy_status === opt.id ? ' active' : ''}`}
              onClick={() => setField('privacy_status', opt.id)}>
              <div className="row" style={{ gap: 6 }}>
                <Icon name={opt.icon} size={15} />
                <strong>{t(opt.labelKey)}</strong>
              </div>
              <span className="faint small">{t(opt.hintKey)}</span>
            </button>
          ))}
        </div>

        {form.privacy_status === 'scheduled' && (
          <label className="field" style={{ maxWidth: 320, marginTop: 6 }}>
            {t('publish.scheduleAt')}
            <input type="datetime-local" value={toLocalInput(form.publish_at)}
              onChange={(e) => setField('publish_at', fromLocalInput(e.target.value))} required />
          </label>
        )}
      </div>

      {/* Playlist, Category, Language */}
      <div className="grid" style={{ borderTop: '1px solid var(--line)', paddingTop: 14 }}>
        <label className="field">
          {t('publish.category')}
          <select value={form.category_id || '27'} onChange={(e) => setField('category_id', e.target.value)}>
            {categories.map((c) => (
              <option key={c.id} value={c.id}>{lang === 'id' ? c.label_id : c.name}</option>
            ))}
          </select>
        </label>
        <label className="field">
          {t('publish.playlist')}
          <select value={form.playlist_id || ''}
            onChange={(e) => {
              const pl = playlists.find((p) => p.id === e.target.value);
              setForm((f) => ({ ...f, playlist_id: e.target.value, playlist_title: pl?.title || '' }));
            }}>
            <option value="">{t('publish.noPlaylist')}</option>
            {playlists.map((pl) => (
              <option key={pl.id} value={pl.id}>{pl.title} ({pl.item_count})</option>
            ))}
          </select>
        </label>
        <label className="field">
          {t('publish.videoLanguage')}
          <select value={form.default_language || 'id'}
            onChange={(e) => setForm((f) => ({ ...f, default_language: e.target.value, default_audio_language: e.target.value, caption_language: e.target.value }))}>
            <option value="id">Indonesia (id)</option>
            <option value="en">English (en)</option>
            <option value="ms">Melayu (ms)</option>
            <option value="ja">日本語 (ja)</option>
            <option value="ko">한국어 (ko)</option>
          </select>
        </label>
      </div>

      {/* Audience & Compliance */}
      <div className="grid">
        <Switch checked={Boolean(form.made_for_kids)} label={t('publish.madeForKids')}
          hint={t('publish.madeForKidsHint')}
          onChange={(v) => setField('made_for_kids', v)} />
        <Switch checked={form.contains_synthetic_media !== false} label={t('publish.syntheticMedia')}
          hint={t('publish.syntheticMediaHint')}
          onChange={(v) => setField('contains_synthetic_media', v)} />
        <Switch checked={form.upload_captions !== false}
          label={`${t('publish.uploadCaptions')}${data.has_srt ? ' ✓' : ''}`}
          hint={data.has_srt ? t('publish.srtReady') : t('publish.srtMissing')}
          onChange={(v) => setField('upload_captions', v)} />
        <Switch checked={Boolean(form.is_short)} label={t('publish.youtubeShorts')}
          hint={data.is_short_recommended ? t('publish.shortsDetected') : t('publish.shortsHint')}
          onChange={(v) => setField('is_short', v)} />
      </div>

      {/* Advanced Studio Options */}
      <div>
        <button type="button" className="btn ghost sm" onClick={() => setShowAdvanced((v) => !v)}>
          <Icon name={showAdvanced ? 'up' : 'down'} size={14} /> {t('publish.advancedOptions')}
        </button>
        {showAdvanced && (
          <div className="stack" style={{ marginTop: 10, padding: 12, background: 'var(--surface-2)', borderRadius: 'var(--radius-sm)' }}>
            <div className="grid">
              <label className="field">
                {t('publish.license')}
                <select value={form.license || 'youtube'} onChange={(e) => setField('license', e.target.value)}>
                  <option value="youtube">Standard YouTube License</option>
                  <option value="creativeCommon">Creative Commons – Attribution</option>
                </select>
              </label>
            </div>
            <div className="grid">
              <Switch checked={form.embeddable !== false} label={t('publish.embeddable')}
                onChange={(v) => setField('embeddable', v)} />
              <Switch checked={form.notify_subscribers !== false} label={t('publish.notifySubscribers')}
                onChange={(v) => setField('notify_subscribers', v)} />
              <Switch checked={form.public_stats_viewable !== false} label={t('publish.publicStats')}
                onChange={(v) => setField('public_stats_viewable', v)} />
            </div>
          </div>
        )}
      </div>

      {/* Action Bar */}
      <div className="row" style={{ borderTop: '1px solid var(--line)', paddingTop: 14, gap: 10 }}>
        {!isUploaded ? (
          <>
            <Button icon="check" loading={saving} onClick={saveDraft}>{t('publish.saveDraft')}</Button>
            <Button className="primary" icon="upload" loading={uploading}
              disabled={busy || !data.has_final || !currentAccount}
              onClick={() => uploadToYouTube()}>
              {form.privacy_status === 'public'
                ? t('publish.publishNow')
                : form.privacy_status === 'scheduled'
                  ? t('publish.uploadScheduled')
                  : t('publish.uploadToStudio')}
            </Button>
            {!data.has_final && <span className="faint small">{t('publish.needFinal')}</span>}
          </>
        ) : (
          <>
            <Button className="primary" icon="check" loading={saving}
              onClick={() => updateRemote(null, Boolean(form.thumbnail_file && form.thumbnail_mode === 'custom'))}>
              {t('publish.updateOnYouTube')}
            </Button>
            <Button icon="upload" loading={uploading} disabled={busy || !data.has_final || !currentAccount}
              onClick={() => uploadToYouTube({ forceNew: true })}>
              {t('publish.uploadNewCopy')}
            </Button>
          </>
        )}
      </div>

      {/* History of Posts / Drafts for this project */}
      {posts.length > 0 && (
        <div className="stack tight" style={{ borderTop: '1px solid var(--line)', paddingTop: 14 }}>
          <div className="row between">
            <h3>{t('publish.historyTitle')}</h3>
            <span className="badge">{posts.length}</span>
          </div>
          <div className="stack tight">
            {posts.map((p) => {
              const acc = accounts.find((a) => a.id === p.account_id);
              return (
                <div key={p.id}
                  className={`post-history-row${p.id === selectedPostId ? ' active' : ''}`}
                  onClick={() => applyPostToForm(p, data)}>
                  <Icon name="youtube" size={15} style={{ color: 'var(--bad)', flexShrink: 0 }} />
                  <div className="grow ellipsis">
                    <strong>{p.payload?.title || project.title || `#${p.id}`}</strong>
                    <div className="faint small">
                      {acc ? acc.name : 'YouTube'} · {timeAgo(p.updated_at, t, lang === 'en' ? 'en-US' : 'id-ID')}
                    </div>
                  </div>
                  <StatusBadge status={ytStatusTone(p.status)} label={ytStatusLabel(p.status, t)} />
                  <button type="button" className="btn ghost icon sm"
                    onClick={(e) => { e.stopPropagation(); deletePost(p); }}
                    title={t('action.delete')} aria-label={t('action.delete')}>
                    <Icon name="trash" size={14} />
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
