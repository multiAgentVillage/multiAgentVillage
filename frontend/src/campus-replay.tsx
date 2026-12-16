import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import type { MapPublicView } from './api/maps';
import type { DomainEvent, ReplayMeta } from './api/simulation';
import { AppProviders } from './app/providers';
import './styles/global.css';
import { CampusMap } from './features/workbench/CampusMap';
import { ReplayTimelineStore } from './features/workbench/replay/replay-projector';
import { resolveMapAssetSpec, SPRITE_SHEET_REGISTRY } from './features/workbench/map/asset-registry';
import type { ReplayDrive } from './features/workbench/map/types';
import terrain from '../public/maps/campus-grid-v1/tileset.png?inline';
import mapData from '../public/maps/campus-grid-v1/tiled.json';

declare const __CAMPUS_REPLAY__: { map: MapPublicView; meta: ReplayMeta; events: DomainEvent[] };

// Standalone build only. The workbench never imports this entry or its recording.
const { map, meta, events } = __CAMPUS_REPLAY__;
const timeline = new ReplayTimelineStore(meta);
timeline.appendEvents(events);
const asset = resolveMapAssetSpec(map.map_id);
asset.tilesetImageUrl = terrain;
asset.embeddedMap = mapData;
const images = import.meta.glob<string>('../public/sprites/*.png', {
  eager: true, import: 'default', query: '?inline',
});
for (const spec of Object.values(SPRITE_SHEET_REGISTRY)) {
  spec.url = images[`../public/sprites/${spec.key}.png`];
}

function clock(ms: number) {
  const seconds = Math.floor(ms / 1000);
  return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':');
}

function projectAt(ms: number) {
  const frame = timeline.projectAtTime(ms);
  return { run: frame.run, events: frame.visibleEvents, timeMs: frame.timeMs, seq: frame.seq };
}

function Recording() {
  const [selected, select] = useState(meta.initial_state.agents.find(a => a.tier === 'core')?.agent_id);
  const [time, setTime] = useState(0);
  const [version, setVersion] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [speed, setSpeed] = useState(2);
  const sample = projectAt(time);
  const end = meta.duration_ms;
  function seek(ms: number) {
    setTime(ms);
    setVersion(v => v + 1);
  }
  const drive: ReplayDrive = {
    playing, speed, durationMs: end, targetTimeMs: time, seekVersion: version,
    projectAt, onTick(ms, _seq, ended) {
      setTime(ms);
      if (ended) setPlaying(false);
    },
  };
  const controls = <div className="atlas-playback">
    <label htmlFor="replay-position">离线日程回放</label>
    <input id="replay-position" aria-label="回放进度" type="range" min="0" max={end} step="100"
      value={time} onChange={event => seek(+event.target.value)} />
    <time>{clock(time)} <span>/ {clock(end)}</span></time>
    <select aria-label="回放速度" value={speed} onChange={e => setSpeed(+e.target.value)}>
      {[1, 2, 4, 8].map(n => <option key={n} value={n}>{n}×</option>)}
    </select>
    <button onClick={() => {
      if (time >= end) seek(0);
      setPlaying(!playing);
    }}>{playing ? '暂停回放' : time >= end ? '重新播放' : '继续回放'}</button>
  </div>;
  return <CampusMap run={sample.run} events={sample.events} connected selected={selected}
    onSelect={select} replayDrive={drive} offline={{ map, controls }} />;
}

createRoot(document.getElementById('root')!).render(<AppProviders><Recording /></AppProviders>);
