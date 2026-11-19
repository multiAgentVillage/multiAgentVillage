import { useEffect, useState } from 'react';
import { Card, Tag } from 'antd';
import type { RunState } from '../../api/simulation';
import { agentPosition, displayTime } from './motion';

export function CampusMap({ run, connected, selectedId, onSelect }: { run: RunState; connected: boolean; selectedId?: string; onSelect: (id: string) => void }) {
  const [clock, setClock] = useState({ run, anchor: performance.now(), elapsed: 0 });
  // Anchor to receipt of the snapshot, never to a server wall clock.
  useEffect(() => { setClock({ run, anchor: performance.now(), elapsed: 0 }); }, [run, connected]);
  useEffect(() => {
    if (!connected || run.status !== 'RUNNING') return;
    let frame = 0;
    const tick = () => { setClock(c => ({ ...c, elapsed: performance.now() - c.anchor })); frame = requestAnimationFrame(tick); };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [connected, run.status]);
  const time = displayTime(run, clock.run === run ? clock.elapsed : 0, connected);
  const legacy = !run.routes?.length;
  const visible = run.locations.filter(l => l.position);
  return <Card title="校园实时地图" extra={<Tag color={connected ? 'green' : 'orange'}>{legacy ? '旧演示 · 静态地图' : connected ? '1× 规则仿真' : '显示已冻结'}</Tag>}>
    <div className="map-toolbar"><span>选择地图上的角色，查看目标与观察记忆</span><strong data-testid="simulation-time">{(time / 1000).toFixed(1)} s</strong></div>
    <svg className="campus-map" viewBox="0 0 800 500" role="group" aria-label="校园地图，五个地点和角色位置">
      <defs><pattern id="map-grid" width="25" height="25" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="#c8dcd4" /></pattern></defs>
      <rect width="800" height="500" rx="18" fill="#f4f8f3" /><rect width="800" height="500" fill="url(#map-grid)" />
      <text x="540" y="408" className="map-caption">CAMPUS / W2</text><text x="540" y="430" className="map-caption-small">观察每一个校园选择</text>
      {run.routes?.map(route => <g key={route.route_id}><polyline points={route.path.map(p => `${p.x},${p.y}`).join(' ')} stroke="#dde7db" strokeWidth="16" fill="none" strokeLinejoin="round" /><polyline points={route.path.map(p => `${p.x},${p.y}`).join(' ')} stroke="#a6bca5" strokeWidth="1.5" strokeDasharray="5 5" fill="none" /></g>)}
      {visible.map(l => <g key={l.location_id} transform={`translate(${l.position!.x},${l.position!.y})`}><rect x="-44" y="-26" width="88" height="52" rx="12" fill="white" stroke="#adc6b5" /><text textAnchor="middle" y="-4" className="map-location">{l.name}</text><text textAnchor="middle" y="15" className="map-capacity">{run.agents.filter(a => !a.action && a.location_id === l.location_id).length} 位角色</text></g>)}
      {run.agents.map((agent, i) => {
        const p = agentPosition(agent, time) ?? run.locations.find(l => l.location_id === agent.location_id)?.position;
        // Old snapshots have their own locations; use a static schematic without substituting the W2 template.
        const fallbackIndex = run.locations.findIndex(l => l.location_id === agent.location_id);
        const base = p ?? { x: 110 + Math.max(0, fallbackIndex) % 3 * 245, y: 110 + Math.floor(Math.max(0, fallbackIndex) / 3) * 190 };
        const peers = run.agents.slice(0, i).filter(a => !a.action && a.location_id === agent.location_id).length;
        const x = base.x + (agent.action ? 0 : -30 + peers * 29), y = base.y + (agent.action ? 0 : 48);
        return <g key={agent.agent_id} role="button" tabIndex={0} aria-label={`选择${agent.name}`} aria-pressed={selectedId === agent.agent_id} onClick={() => onSelect(agent.agent_id)} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(agent.agent_id); } }} transform={`translate(${x},${y})`} className="map-agent" data-agent-id={agent.agent_id}>
          <title>{agent.name} · {agent.action ? '移动中' : agent.location_name ?? '途中停止'}</title><circle r={selectedId === agent.agent_id ? 17 : 14} fill={selectedId === agent.agent_id ? '#245e55' : '#fff'} stroke="#397d6c" strokeWidth="2" /><text textAnchor="middle" y="4" fill={selectedId === agent.agent_id ? '#fff' : '#245e55'}>{agent.name.slice(0, 1)}</text>
        </g>;
      })}
      {!visible.length && run.locations.map((l, i) => <text key={l.location_id} x={110 + i % 3 * 245} y={100 + Math.floor(i / 3) * 190} textAnchor="middle" className="map-location">{l.name}</text>)}
    </svg>
    <div className="map-legend"><span><i />角色位置</span><span>虚线路径 · 按分段耗时显示</span><span>暂停、终态及断线时停止外推</span></div>
  </Card>;
}
