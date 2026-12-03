import React from 'react';
import { api } from '../../api.js';
import { go } from '../../App.jsx';
import Icon from '../Icon.jsx';
import { Button, useToast } from '../kit.jsx';
import { useT } from '../../i18n.jsx';

/** The season of a series project: its episodes by phase, this one marked, and
 *  the button that creates the next episode with the same cast and places.
 *  Hidden for a single video. */
export default function SeriesCard({ project, busy }) {
  const t = useT();
  const toast = useToast();
  const [open, setOpen] = React.useState(false);
  const [working, setWorking] = React.useState(false);
  const o = project.options;
  const episodes = o.series_outline?.episodes || [];
  const number = Number(o.episode || 1);
  const wantsSeries = Number(o.episodes ?? 1) !== 1;
  if (!episodes.length) {
    if (!wantsSeries || project.scenes.length) return null;
    return (
      <div className="card">
        <h3 className="row" style={{ gap: 8 }}><Icon name="layers" /> {t('series.title')}</h3>
        <div className="faint small" style={{ marginTop: 6 }}>{t('series.notYet')}</div>
      </div>
    );
  }
  const last = number >= episodes.length;

  async function next() {
    setWorking(true);
    try {
      const created = await api.post(`/projects/${project.id}/next-episode`);
      toast(t('series.created', { n: created.options.episode }), 'ok');
      go(`/projects/${created.id}`);
    } catch (err) {
      toast(err.message, 'bad');
    } finally {
      setWorking(false);
    }
  }

  return (
    <div className="card">
      <div className="row between">
        <h3 className="row" style={{ gap: 8, cursor: 'pointer' }} onClick={() => setOpen(!open)}>
          <Icon name="layers" /> {t('series.episodeOf', { n: number, total: episodes.length })}
          <Icon name="chevron" className={`chev${open ? ' open' : ''}`} />
        </h3>
        {!last && (
          <Button className="sm primary" icon="plus" loading={working} disabled={busy || working || !project.scenes.length}
            title={t('series.nextHint')} onClick={next}>{t('series.next', { n: number + 1 })}</Button>
        )}
      </div>
      {o.series_outline?.logline && <div className="faint small" style={{ marginTop: 6 }}>{o.series_outline.logline}</div>}
      {last && <div className="faint small" style={{ marginTop: 6 }}>{t('series.last')}</div>}
      {open && (
        <div className="stack tight" style={{ marginTop: 10 }}>
          {episodes.map((ep, i) => (
            <div key={i} style={{ padding: '8px 0', borderTop: '1px solid var(--line)', opacity: i + 1 < number ? 0.7 : 1 }}>
              <div className="row" style={{ gap: 6 }}>
                <b>{i + 1}. {ep.title}</b>
                {ep.phase && <span className="badge">{t(`series.phase.${ep.phase}`)}</span>}
                {i + 1 === number && <span className="badge info">{t('series.thisEpisode')}</span>}
              </div>
              <div className="faint small">{ep.summary}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
