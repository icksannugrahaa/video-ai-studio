// Pure helpers shared by the editor components.

export const JOB_LABEL = {
  plan: 'job.kind.plan', render: 'job.kind.render', edit: 'job.kind.edit', regenerate: 'job.kind.regenerate',
  compose: 'job.kind.compose', music_prompt: 'job.kind.music_prompt', preview: 'job.kind.preview',
};

export const RESUMABLE = ['render', 'edit', 'regenerate'];

/** done | stale (edited after its clip was made) | running | failed | pending */
export function sceneState(scene) {
  if (scene.clip_status === 'done') return scene.clip_version === scene.version ? 'done' : 'stale';
  if (scene.clip_status === 'running') return 'running';
  if (scene.clip_status === 'failed') return 'failed';
  return 'pending';
}

export const SCENE_LABEL = {
  done: 'sb.stateDone', stale: 'sb.stateStale', running: 'sb.stateRunning', failed: 'sb.stateFailed', pending: 'sb.statePending',
};

export const totalSeconds = (scenes) => scenes.reduce((a, s) => a + Number(s.duration || 0), 0);

export function isActive(job) {
  return Boolean(job) && (job.status === 'queued' || job.status === 'running');
}

// Progress bands of a render job, as set by the backend (engine._render / _compose):
// clips 0–0.65, narration 0.65–0.8, preparing + joining clips up to 0.93, final mix after.
// Song mode has no narration, so joining starts at 0.65 there.
const CLIPS_END = 0.65;
const NARRATION_END = 0.8;
const MIX_START = 0.93;

/** Render-type job that makes clips for the whole storyboard (not a single-scene regenerate). */
export function makesAllClips(job) {
  if (!job) return false;
  if (job.kind === 'regenerate') return !job.payload?.only && job.payload !== undefined;
  return job.kind === 'render' || job.kind === 'edit';
}

/**
 * Whole-project progress (0–1). The backend counts clip progress over the clips this
 * job still has to make, so a resumed render with 22/26 clips done starts at 0%.
 * While clips are being made, use the share of all clips that are done instead.
 */
export function overallProgress(job, done, total) {
  const pct = job?.progress || 0;
  if (!makesAllClips(job) || !total || pct >= CLIPS_END) return pct;
  const start = job.kind === 'edit' ? 0.1 : 0;
  return Math.max(pct, start + (CLIPS_END - start) * (done / total));
}

/**
 * The steps of a job with their state: done | current | todo.
 * Only render-type and compose jobs have more than one step.
 */
export function jobPhases(job, { song = false } = {}) {
  if (!job) return [];
  const pct = job.progress || 0;
  let phases;
  if (job.kind === 'compose') {
    phases = [['join', 0, MIX_START], ['mix', MIX_START, 1]];
  } else if (job.kind === 'regenerate' && job.payload?.only) {
    return [];
  } else if (['render', 'edit', 'regenerate'].includes(job.kind)) {
    phases = [
      ...(job.kind === 'edit' ? [['edit', 0, 0.1]] : []),
      ['clips', job.kind === 'edit' ? 0.1 : 0, CLIPS_END],
      ...(song ? [] : [['narration', CLIPS_END, NARRATION_END]]),
      ['join', song ? CLIPS_END : NARRATION_END, MIX_START],
      ['mix', MIX_START, 1],
    ];
  } else {
    return [];
  }
  const finished = job.status === 'succeeded';
  const queued = job.status === 'queued';
  return phases.map(([id, from, to]) => {
    let state = 'todo';
    if (finished || pct >= to) state = 'done';
    else if (!queued && pct >= from) state = 'current';
    return { id, state };
  });
}
