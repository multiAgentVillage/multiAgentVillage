import { useState } from 'react';
import type { MapPublicView, MapSpot } from '../../../api/maps';
import type { AgentSummary, RunState } from '../../../api/simulation';
import { resolveSpriteSheetSpec, spritePortraitStyle } from './asset-registry';
import { groupsForMap } from './campus-layout';

interface DirectoryProps {
  run: RunState;
  map: MapPublicView;
  spots: MapSpot[];
  selected?: string;
  onAgent: (id: string) => void;
  onLocation: (id: string) => void;
  locationId?: string;
}

function Portrait({ agent }: { agent: AgentSummary }) {
  const spec = resolveSpriteSheetSpec(agent.sprite_key);
  return <span aria-hidden className="atlas-avatar" style={spritePortraitStyle(spec)} />;
}

export function CampusDirectory({ run, map, spots, selected, onAgent, onLocation, locationId }: DirectoryProps) {
  const [tab, setTab] = useState<'agents' | 'places'>('agents');
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');
  const query = search.trim().toLowerCase();
  const match = (s: string) => s.toLowerCase().includes(query);
  const current = run.agents.find(a => a.agent_id === selected);
  const coreCount = run.agents.filter(a => (a.tier ?? 'core') === 'core').length;
  const playerCount = run.agents.filter(a => a.tier === 'player').length;
  const tierLabel = (a: AgentSummary) => a.tier === 'player' ? '玩家' : a.tier === 'background' ? '背景' : '核心';
  const placeNames = new Map(run.locations.map(item => [item.location_id, item.name]));
  const roomNames = new Map(map.arenas.map(a => [a.arena_id, a.name]));
  const describe = (a: AgentSummary) => {
    if (a.action) return a.action.to_location_id
      ? '前往' + (placeNames.get(a.action.to_location_id) ?? a.action.to_location_id) : '前往选中位置';
    return (a.location_id && placeNames.get(a.location_id)) || a.location_name
      || roomNames.get(a.arena_id ?? '') || '暂无地点';
  };
  const agents = run.agents.filter(a => (filter === 'all' || (a.tier ?? 'core') === filter)
    && match(a.name + ' ' + describe(a))).sort((a, b) => Number(a.tier === 'background') - Number(b.tier === 'background'));
  const groups = groupsForMap(map, spots).map(group => ({
    ...group, spots: group.spots.filter(s => match([group.name, roomNames.get(s.arena_id), s.name].join(' '))),
  })).filter(group => group.spots.length);
  const focus = spots.find(s => s.location_id === locationId);
  const here = focus ? run.locations.find(loc => loc.location_id === focus.location_id) : null;
  const occupants = (id: string) => run.agents.filter(a => !a.action && a.location_id === id);
  const present = focus ? occupants(focus.location_id) : [];
  function switchTab(next: 'agents' | 'places') {
    setTab(next);
    setSearch('');
  }
  return <aside className="atlas-directory" aria-label="校园索引">
    <div className="atlas-tabs">
      <button aria-pressed={tab === 'agents'} onClick={() => switchTab('agents')}>角色 <b>{run.agents.length}</b></button>
      <button aria-pressed={tab === 'places'} onClick={() => switchTab('places')}>地点 <b>{spots.length}</b></button>
    </div>
    <div className="atlas-search">
      <svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
        <circle cx="8" cy="8" r="5.5"/><path d="M12 12l5 5"/>
      </svg>
      <input type="search" aria-label="搜索校园" placeholder={tab === 'agents' ? '搜索姓名或地点' : '搜索功能区或地点'}
        value={search} onChange={e => setSearch(e.target.value)} />
    </div>
    {tab === 'agents' ? <>
      <div className="atlas-filters">
        {[['all', '全部', run.agents.length], ['core', '核心', coreCount],
          ['background', '背景', run.agents.length - coreCount - playerCount],
          ...(playerCount ? [['player', '玩家', playerCount]] : [])].map(([key, label, n]) => (
          <button key={key} aria-pressed={filter === key} onClick={() => setFilter(String(key))}>{label} {n}</button>
        ))}
      </div>
      {current && <div className="atlas-current" data-testid="atlas-current">
        <Portrait agent={current} />
        <div><strong>{current.name}</strong><small>{tierLabel(current)}</small>
          <span>{describe(current)}</span>
          {current.activity_description && <span>{current.activity_description}</span>}
        </div>
      </div>}
      <div className="atlas-list" key={filter + query}>
        {agents.map(a => <button className="atlas-person" key={a.agent_id} onClick={() => onAgent(a.agent_id)}
          aria-pressed={a.agent_id === selected} aria-label={`跟随${a.name}`}>
          <Portrait agent={a} />
          <span><strong>{a.name}</strong><span>{describe(a)}</span></span>
          <small>{tierLabel(a)}</small>
        </button>)}
        {!agents.length && <p>没有匹配的角色</p>}
      </div>
    </> : <>
      {focus && <div className="atlas-current atlas-place-detail">
        <div><strong>{focus.name}</strong><small>{here?.is_open ? '开放' : '关闭'}</small>
          <span>{roomNames.get(focus.arena_id)} · {present.length} 人停留
            {focus.capacity !== null && ` · 标注容量 ${focus.capacity}`}</span>
          {focus.info_text && <span className="atlas-place-info" data-testid="atlas-place-info">{focus.info_text}</span>}
          {present.length > 0 && <span>{present.map(a => a.name).join('、')}</span>}
          {here?.notes?.length ? <span>留言 {here.notes.length} 条</span> : null}
        </div>
      </div>}
      <div className="atlas-list" key={'spots' + query}>
        {groups.map(group => <section key={group.sector_id}>
          <h3>{group.name}</h3>
          {group.spots.map(spot => <button className="atlas-place" data-location-id={spot.location_id} key={spot.location_id}
            aria-pressed={spot.location_id === locationId} onClick={() => onLocation(spot.location_id)}>
            <span>{spot.name}</span><small>{occupants(spot.location_id).length} 人</small>
          </button>)}
        </section>)}
        {!groups.length && <p>没有匹配的地点</p>}
      </div>
    </>}
  </aside>;
}
