import React from 'react';
import { api } from '../../api.js';
import Icon from '../Icon.jsx';
import { Button, CopyButton, Empty, StatusBadge, Switch, timeAgo, useDialog, useToast } from '../kit.jsx';
import { useT, useI18n } from '../../i18n.jsx';

const UPCOMING_PLATFORMS = [
  { id: 'tiktok', name: 'TikTok', descKey: 'publish.platformTiktokDesc' },
  { id: 'instagram', name: 'Instagram Reels', descKey: 'publish.platformInstagramDesc' },
  { id: 'facebook', name: 'Facebook Reels', descKey: 'publish.platformFacebookDesc' },
];

function fmtCount(n) {
  const num = Number(n || 0);
  if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(1)}M`;
  if (num >= 1_000) return `${(num / 1_000).toFixed(1)}K`;
  return String(num);
}

export default function PublishSettingsTab({ me }) {
  const t = useT();
  const { lang } = useI18n();
  const toast = useToast();
  const dialog = useDialog();
  const isAdmin = me?.role === 'admin';

  const [cfg, setCfg] = React.useState(null);
  const [accounts, setAccounts] = React.useState([]);
  const [oauthForm, setOauthForm] = React.useState({ client_id: '', client_secret: '', redirect_uri: '' });
  const [jsonText, setJsonText] = React.useState('');
  const [showJson, setShowJson] = React.useState(false);
  const [showGuide, setShowGuide] = React.useState(false);
  const [savingOauth, setSavingOauth] = React.useState(false);
  const [connecting, setConnecting] = React.useState(false);
  const [syncingId, setSyncingId] = React.useState(null);
  const [defaults, setDefaults] = React.useState(null);
  const [savingDefaults, setSavingDefaults] = React.useState(false);
  const [manualOpen, setManualOpen] = React.useState(false);
  const [manualToken, setManualToken] = React.useState('');
  const [manualBusy, setManualBusy] = React.useState(false);
  const fileRef = React.useRef(null);

  const load = React.useCallback(() => Promise.all([
    api.get('/publish/youtube/config'),
    api.get('/publish/accounts?platform=youtube'),
  ]).then(([c, accs]) => {
    setCfg(c);
    setAccounts(accs);
    setOauthForm({ client_id: c.client_id || '', client_secret: '', redirect_uri: c.redirect_uri || '' });
    setDefaults(c.defaults || {});
  }).catch((e) => toast(e.message, 'bad')), [toast]);

  React.useEffect(() => { load(); }, [load]);

  async function saveOauth(e) {
    e.preventDefault();
    setSavingOauth(true);
    try {
      const body = showJson && jsonText.trim()
        ? { client_secret_json: jsonText.trim(), redirect_uri: '' }
        : {
          client_id: oauthForm.client_id,
          client_secret: oauthForm.client_secret || undefined,
          redirect_uri: oauthForm.redirect_uri,
        };
      const saved = await api.put('/publish/youtube/config', body);
      setCfg(saved);
      setOauthForm({ client_id: saved.client_id || '', client_secret: '', redirect_uri: saved.redirect_uri || '' });
      setJsonText('');
      setShowJson(false);
      toast(t('publish.oauthSaved'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSavingOauth(false);
    }
  }

  async function resetOauth() {
    if (!(await dialog.confirm({
      title: t('publish.resetOauthTitle'),
      body: t('publish.resetOauthBody'),
      confirmLabel: t('publish.resetOauth'),
      danger: true,
    }))) return;
    setSavingOauth(true);
    try {
      const cleared = await api.del('/publish/youtube/config');
      setCfg(cleared);
      setOauthForm({ client_id: '', client_secret: '', redirect_uri: '' });
      setJsonText('');
      setShowJson(false);
      toast(t('publish.oauthReset'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSavingOauth(false);
    }
  }

  function handleJsonFile(e) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    file.text().then((txt) => {
      setJsonText(txt);
      setShowJson(true);
      toast(t('publish.jsonLoaded'), 'ok');
    }).catch(() => toast(t('publish.jsonReadError'), 'bad'));
  }

  async function startOAuth() {
    setConnecting(true);
    try {
      const res = await api.post('/publish/youtube/oauth/start');
      window.location.href = res.auth_url;
    } catch (err) {
      toast(err.message, 'bad');
      setConnecting(false);
    }
  }

  async function connectManual(e) {
    e.preventDefault();
    if (!manualToken.trim()) return;
    setManualBusy(true);
    try {
      const acc = await api.post('/publish/youtube/accounts/manual', { refresh_token: manualToken.trim() });
      toast(t('publish.channelConnected', { name: acc.name }), 'ok');
      setManualToken('');
      setManualOpen(false);
      load();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setManualBusy(false);
    }
  }

  async function syncAcc(acc) {
    setSyncingId(acc.id);
    try {
      await api.post(`/publish/accounts/${acc.id}/sync`);
      toast(t('publish.channelSynced', { name: acc.name }), 'ok');
      load();
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSyncingId(null);
    }
  }

  async function makeDefault(acc) {
    try {
      await api.post(`/publish/accounts/${acc.id}/default`);
      toast(t('publish.defaultSet', { name: acc.name }), 'ok');
      load();
    } catch (err) {
      toast(err.message, 'bad');
    }
  }

  async function disconnect(acc) {
    if (!(await dialog.confirm({
      title: t('publish.disconnectTitle'),
      body: t('publish.disconnectBody', { name: acc.name }),
      confirmLabel: t('publish.disconnect'),
      danger: true,
    }))) return;
    try {
      await api.del(`/publish/accounts/${acc.id}`);
      toast(t('publish.disconnected'), 'ok');
      load();
    } catch (err) {
      toast(err.message, 'bad');
    }
  }

  async function saveDefaults(patch) {
    const next = { ...(defaults || {}), ...patch };
    setDefaults(next);
    setSavingDefaults(true);
    try {
      const saved = await api.put('/publish/youtube/defaults', patch);
      setDefaults(saved);
      toast(t('publish.defaultsSaved'), 'ok');
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setSavingDefaults(false);
    }
  }

  const categories = cfg?.categories || [];

  return (
    <div className="stack">
      {/* Platform overview strip */}
      <div className="platform-strip">
        <div className="platform-pill active">
          <span className="platform-ico yt"><Icon name="youtube" size={18} /></span>
          <div className="grow">
            <strong>YouTube Studio</strong>
            <div className="faint small">
              {accounts.length > 0
                ? t('publish.connectedCount', { n: accounts.length })
                : (cfg?.configured ? t('publish.oauthReady') : t('publish.oauthNeeded'))}
            </div>
          </div>
          <StatusBadge status={accounts.length > 0 ? 'done' : cfg?.configured ? 'planned' : 'draft'}
            label={accounts.length > 0 ? t('publish.ready') : cfg?.configured ? t('publish.oauthReadyShort') : t('publish.notConfigured')} />
        </div>
        {UPCOMING_PLATFORMS.map((p) => (
          <div key={p.id} className="platform-pill muted-pill">
            <span className="platform-ico"><Icon name="share" size={16} /></span>
            <div className="grow">
              <strong>{p.name}</strong>
              <div className="faint small">{t(p.descKey)}</div>
            </div>
            <span className="badge">{t('publish.comingSoon')}</span>
          </div>
        ))}
      </div>

      {/* Connected YouTube Channels */}
      <div className="card stack">
        <div className="card-head" style={{ marginBottom: 0 }}>
          <div>
            <h2><Icon name="youtube" size={16} style={{ verticalAlign: -2, marginRight: 6, color: 'var(--bad)' }} />{t('publish.channelsTitle')}</h2>
            <div className="sub faint small">{t('publish.channelsHint')}</div>
          </div>
          <div className="row">
            <Button className="sm" icon="key" disabled={!cfg?.configured} onClick={() => setManualOpen((v) => !v)}>
              {t('publish.manualToken')}
            </Button>
            <Button className="primary" icon="youtube" loading={connecting} disabled={!cfg?.configured} onClick={startOAuth}>
              {t('publish.connectChannel')}
            </Button>
          </div>
        </div>

        {!cfg?.configured && (
          <div className="alert warn">
            <Icon name="alert" />
            <div>{isAdmin ? t('publish.setupOauthFirstAdmin') : t('publish.setupOauthFirstUser')}</div>
          </div>
        )}

        {manualOpen && (
          <form className="card stack" style={{ background: 'var(--surface-2)', margin: 0, borderColor: 'var(--accent)' }} onSubmit={connectManual}>
            <div className="card-head" style={{ margin: 0 }}>
              <h3>{t('publish.manualTokenTitle')}</h3>
              <button type="button" className="btn ghost icon" onClick={() => setManualOpen(false)} aria-label={t('action.close')}>
                <Icon name="x" />
              </button>
            </div>
            <p className="muted small" style={{ margin: 0 }}>{t('publish.manualTokenHint')}</p>
            <label className="field">
              Refresh Token (Google OAuth)
              <input type="password" autoComplete="off" value={manualToken}
                placeholder="1//0g..." onChange={(e) => setManualToken(e.target.value)} required />
            </label>
            <div className="row">
              <Button className="primary sm" icon="check" type="submit" loading={manualBusy}>{t('publish.connectNow')}</Button>
              <button type="button" className="btn ghost sm" onClick={() => setManualOpen(false)}>{t('action.cancel')}</button>
            </div>
          </form>
        )}

        {accounts.length === 0 ? (
          <Empty icon="youtube" title={t('publish.noChannels')}>
            {t('publish.noChannelsHint')}
          </Empty>
        ) : (
          <div className="stack">
            {accounts.map((acc) => {
              const meta = acc.meta || {};
              const playlists = meta.playlists || [];
              return (
                <div key={acc.id} className="profile-card">
                  {acc.avatar_url
                    ? <img src={acc.avatar_url} alt={acc.name} className="channel-avatar" />
                    : <span className="ico"><Icon name="youtube" size={20} /></span>}
                  <div className="grow stack tight">
                    <div className="row" style={{ gap: 8 }}>
                      <strong>{acc.name}</strong>
                      {acc.handle && <span className="faint small">{acc.handle}</span>}
                      {acc.is_default && <span className="badge accent">{t('publish.defaultBadge')}</span>}
                      <StatusBadge
                        status={acc.status === 'connected' ? 'succeeded' : 'failed'}
                        label={acc.status === 'connected' ? t('publish.statusConnected') : t('publish.statusExpired')}
                      />
                    </div>
                    <div className="kv">
                      <span><b>{fmtCount(meta.subscribers)}</b> subscriber</span>
                      <span><b>{fmtCount(meta.video_count)}</b> video</span>
                      <span><b>{playlists.length}</b> playlist</span>
                      {meta.synced_at && <span className="faint">{t('publish.syncedAgo', { when: timeAgo(meta.synced_at, t, lang === 'en' ? 'en-US' : 'id-ID') })}</span>}
                    </div>
                    {acc.last_error && <div className="small" style={{ color: 'var(--bad)' }}>{acc.last_error}</div>}
                  </div>
                  <div className="row">
                    <Button className="sm" icon="refresh" loading={syncingId === acc.id} onClick={() => syncAcc(acc)}>
                      {t('publish.sync')}
                    </Button>
                    {!acc.is_default && (
                      <Button className="sm" onClick={() => makeDefault(acc)}>{t('publish.setDefault')}</Button>
                    )}
                    <Button className="sm danger" icon="trash" onClick={() => disconnect(acc)}>{t('publish.disconnect')}</Button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* OAuth 2.0 Credentials Configuration (stored encrypted in DB) */}
      <div className="card stack">
        <div className="card-head" style={{ marginBottom: 0 }}>
          <div>
            <h2>{t('publish.oauthTitle')}</h2>
            <div className="sub faint small">{t('publish.oauthHint')}</div>
          </div>
          <div className="row">
            <button type="button" className="btn ghost sm" onClick={() => setShowGuide((v) => !v)}>
              <Icon name="info" size={14} /> {t('publish.setupGuide')}
            </button>
            {isAdmin && (
              <>
                <input ref={fileRef} type="file" accept=".json,application/json" style={{ display: 'none' }} onChange={handleJsonFile} />
                <Button className="sm" icon="upload" onClick={() => fileRef.current?.click()}>
                  {t('publish.importJson')}
                </Button>
              </>
            )}
          </div>
        </div>

        {cfg?.effective_redirect_uri && (
          <div className="stack tight">
            <span className="faint small">{t('publish.redirectUriLabel')}</span>
            <div className="token-box">
              <span className="mono grow ellipsis">{cfg.effective_redirect_uri}</span>
              <CopyButton text={cfg.effective_redirect_uri} />
            </div>
          </div>
        )}

        {showGuide && (
          <div className="alert info" style={{ alignItems: 'flex-start' }}>
            <Icon name="info" />
            <ol className="small" style={{ margin: 0, paddingLeft: 18, display: 'grid', gap: 4 }}>
              <li>{t('publish.guideStep1')}</li>
              <li>{t('publish.guideStep2')}</li>
              <li>{t('publish.guideStep3')}</li>
              <li>{t('publish.guideStep4')}</li>
            </ol>
          </div>
        )}

        {isAdmin ? (
          <form className="stack" onSubmit={saveOauth}>
            {showJson ? (
              <label className="field">
                <span>{t('publish.pasteJsonLabel')}</span>
                <textarea rows={5} className="mono" value={jsonText}
                  placeholder='{"web":{"client_id":"...","client_secret":"...","redirect_uris":[...]}}'
                  onChange={(e) => setJsonText(e.target.value)} />
              </label>
            ) : (
              <div className="grid">
                <label className="field">
                  Google OAuth Client ID
                  <input value={oauthForm.client_id} placeholder="123456-abc.apps.googleusercontent.com"
                    onChange={(e) => setOauthForm({ ...oauthForm, client_id: e.target.value })} required />
                </label>
                <label className="field">
                  <span>
                    Google OAuth Client Secret{' '}
                    {cfg?.has_client_secret && <span className="hint">{t('settings.apiKeyKeep', { mask: cfg.client_secret_masked })}</span>}
                  </span>
                  <input type="password" autoComplete="off" value={oauthForm.client_secret}
                    placeholder={cfg?.has_client_secret ? '••••••••' : 'GOCSPX-...'}
                    onChange={(e) => setOauthForm({ ...oauthForm, client_secret: e.target.value })}
                    required={!cfg?.has_client_secret} />
                </label>
                <label className="field">
                  <span>Redirect URI Override <span className="hint">{t('publish.optional')}</span></span>
                  <input value={oauthForm.redirect_uri} placeholder={cfg?.default_redirect_uri || ''}
                    onChange={(e) => setOauthForm({ ...oauthForm, redirect_uri: e.target.value })} />
                </label>
              </div>
            )}
            <div className="row">
              <Button className="primary" icon="check" type="submit" loading={savingOauth}>{t('publish.saveOauth')}</Button>
              <button type="button" className="btn ghost sm" onClick={() => setShowJson((v) => !v)}>
                {showJson ? t('publish.useFields') : t('publish.pasteJsonBtn')}
              </button>
              {(cfg?.configured || cfg?.client_id || cfg?.redirect_uri) && (
                <Button type="button" className="sm danger" icon="trash" loading={savingOauth} onClick={resetOauth}>
                  {t('publish.resetOauth')}
                </Button>
              )}
            </div>
          </form>
        ) : (
          <p className="muted small" style={{ margin: 0 }}>
            {cfg?.configured ? t('publish.oauthConfiguredByAdmin') : t('publish.oauthMissingByAdmin')}
          </p>
        )}
      </div>

      {/* Default YouTube Studio Upload Preferences */}
      {defaults && (
        <div className="card stack">
          <div className="card-head" style={{ marginBottom: 0 }}>
            <div>
              <h2>{t('publish.defaultsTitle')}</h2>
              <div className="sub faint small">{t('publish.defaultsHint')}</div>
            </div>
            {savingDefaults && <span className="faint small">{t('publish.saving')}</span>}
          </div>
          <div className="grid">
            <label className="field">
              {t('publish.defaultVisibility')}
              <select value={defaults.privacy_status || 'private'}
                onChange={(e) => saveDefaults({ privacy_status: e.target.value })}>
                <option value="private">{t('publish.visPrivate')}</option>
                <option value="unlisted">{t('publish.visUnlisted')}</option>
                <option value="public">{t('publish.visPublic')}</option>
              </select>
            </label>
            <label className="field">
              {t('publish.category')}
              <select value={defaults.category_id || '27'}
                onChange={(e) => saveDefaults({ category_id: e.target.value })}>
                {categories.map((c) => (
                  <option key={c.id} value={c.id}>{lang === 'id' ? c.label_id : c.name}</option>
                ))}
              </select>
            </label>
            <label className="field">
              {t('publish.thumbnailMode')}
              <select value={defaults.thumbnail_mode || 'auto'}
                onChange={(e) => saveDefaults({ thumbnail_mode: e.target.value })}>
                <option value="auto">{t('publish.thumbAuto')}</option>
                <option value="none">{t('publish.thumbNone')}</option>
              </select>
            </label>
          </div>
          <div className="grid">
            <Switch checked={Boolean(defaults.made_for_kids)} label={t('publish.madeForKids')}
              hint={t('publish.madeForKidsHint')}
              onChange={(v) => saveDefaults({ made_for_kids: v })} />
            <Switch checked={defaults.contains_synthetic_media !== false} label={t('publish.syntheticMedia')}
              hint={t('publish.syntheticMediaHint')}
              onChange={(v) => saveDefaults({ contains_synthetic_media: v })} />
            <Switch checked={defaults.upload_captions !== false} label={t('publish.uploadCaptions')}
              hint={t('publish.uploadCaptionsHint')}
              onChange={(v) => saveDefaults({ upload_captions: v })} />
            <Switch checked={Boolean(defaults.auto_post_on_render)} label={t('publish.autoPostDefault')}
              hint={t('publish.autoPostDefaultHint')}
              onChange={(v) => saveDefaults({ auto_post_on_render: v })} />
          </div>
        </div>
      )}
    </div>
  );
}
