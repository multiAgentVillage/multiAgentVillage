import { useState } from 'react';
import { Alert, Button, Input, Select, Space, Tooltip } from 'antd';
import { READ_ONLY_REASON } from '../../api/access-mode';
import type { ActivityConfig, CampusConfigV3 } from '../../api/experiments';
import { campusTime, simulationTime } from './campus-time';
import { newRequestId } from './event-state';

export function conflicts(items: ActivityConfig[]) {
  const warnings: string[] = [];
  items.forEach((a, i) => {
    const places = new Set([a.location_id, ...(a.participant_location_ids ?? [])]);
    for (const b of items.slice(i + 1)) {
      if (a.starts_at_ms >= b.ends_at_ms || b.starts_at_ms >= a.ends_at_ms) continue;
      const sameHost = a.host_agent_id && a.host_agent_id === b.host_agent_id;
      const overlap = [b.location_id, ...(b.participant_location_ids ?? [])].some(p => places.has(p));
      if (sameHost || overlap) warnings.push(`${a.name} 与 ${b.name} 时段重合，${sameHost ? '主持人相同' : '场地共用'}。`);
    }
  });
  return warnings;
}

export function ActivityEditor({ config, agents: liveAgents, locked, readOnly = false, update }: {
  config: CampusConfigV3;
  agents?: ReadonlyArray<{ agent_id: string; name: string }>;
  locked: boolean;
  readOnly?: boolean;
  update: (items: ActivityConfig[]) => void;
}) {
  const [justAddedId, setJustAddedId] = useState<string | null>(null);
  const clock = config.campus_clock!;
  const items = config.activities;
  const writeLocked = locked || readOnly;
  const locations = config.locations.map(l => ({ label: l.name, value: l.location_id }));
  const agents = (liveAgents ?? config.agents).map(a => ({ label: a.name, value: a.agent_id }));
  const add = (source?: ActivityConfig) => {
    if (writeLocked) return;
    const location_id = locations[0].value;
    const id = newRequestId();
    const item: ActivityConfig = source ? { ...source, name: source.name + '（副本）' } : {
      name: '新活动', activity_type: 'open', location_id, participant_location_ids: [location_id],
      starts_at_ms: 0, ends_at_ms: Math.ceil(3600000 / clock.time_multiplier), activity_id: '',
    };
    setJustAddedId(id);
    update([...items, { ...item, activity_id: id }]);
  };
  const warnings = conflicts(items);
  return <section className="public-activities">
    <div className="activity-row activity-toolbar">
      <strong>校园活动 · {items.length}/20</strong>
      <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
        <Button type="primary" className="activity-add-btn" data-testid="activity-add"
          disabled={writeLocked || items.length >= 20} onClick={() => add()}>＋ 添加活动</Button>
      </Tooltip>
    </div>
    {warnings.length > 0 && <Alert type="warning" title={warnings.join(' ')} />}
    {[...items].sort((a,b)=>a.starts_at_ms-b.starts_at_ms).map(a => {
      const patch = (fields: Partial<ActivityConfig>) => {
        if (writeLocked) return;
        update(items.map(b => a === b ? { ...a, ...fields } : b));
      };
      return <details key={a.activity_id} open={a.activity_id === justAddedId ? true : undefined}
        onToggle={e => { if (!e.currentTarget.open && a.activity_id === justAddedId) setJustAddedId(null); }}>
        <summary>
          <time>{campusTime(clock,a.starts_at_ms).replace('T',' ')}</time>
          <span>{a.name}</span>
          <small>{a.activity_type === 'hosted' ? '主持型' : a.activity_type ? '自由参与' : '历史规则'}</small>
        </summary>
        <fieldset disabled={locked}>
          <label>名称<Input value={a.name} readOnly={readOnly} onChange={e => patch({ name: e.target.value })} /></label>
          <label>简介<Input.TextArea maxLength={300} readOnly={readOnly} autoSize={{ minRows: 2 }} value={a.description ?? ''} onChange={e => patch({ description: e.target.value })} /></label>
          <label>活动性质<Select disabled={writeLocked} value={a.activity_type ?? '历史规则（选择性质后升级）'}
            options={[{ value: 'hosted', label: '主持型', disabled: !agents.length }, { value: 'open', label: '自由参与' }]}
            onChange={value => patch({ activity_type: value === 'hosted' ? 'hosted' : 'open', host_agent_id: value === 'hosted' ? agents[0]?.value : undefined,
              participant_location_ids: a.participant_location_ids ?? [a.location_id] })} /></label>
          {a.activity_type === 'hosted' && <label>主持人<Select options={agents} disabled={writeLocked} value={a.host_agent_id}
            onChange={host_agent_id => patch({ host_agent_id })} /></label>}
          <label>主要地点<Select options={locations} disabled={writeLocked} value={a.location_id}
            onChange={location_id => patch({ location_id, participant_location_ids: a.activity_type ? [location_id] : undefined })} /></label>
          {a.activity_type && <label>合法参与地点（同一区域）<Select mode="multiple" options={locations} disabled={writeLocked}
            value={a.participant_location_ids ?? [a.location_id]} onChange={participant_location_ids => patch({ participant_location_ids })} /></label>}
          {(['starts_at_ms', 'ends_at_ms'] as const).map(key => <label key={key}>{key === 'starts_at_ms' ? '开始' : '结束'}
            <Input type="datetime-local" min={clock.start_at} disabled={writeLocked} value={campusTime(clock, a[key])}
              onChange={e => { if (e.target.value.length === 16) patch({ [key]: simulationTime(clock, e.target.value) }); }} /></label>)}
          {a.ends_at_ms <= a.starts_at_ms && <Alert type="warning" title="结束须晚于开始" />}
          <Space>
            <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
              <Button disabled={writeLocked || items.length >= 20} onClick={() => add(a)}>复制</Button>
            </Tooltip>
            <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
              <Button danger disabled={writeLocked} onClick={() => { if (!writeLocked) update(items.filter(b => b !== a)); }}>删除</Button>
            </Tooltip>
          </Space>
        </fieldset>
      </details>;
    })}
    <small>{readOnly ? '只读演示模式：可展开查看所有活动详情，暂不支持修改或新增。' : '修改只影响之后创建的运行。主持人与场地时间冲突不阻止保存。'}</small>
  </section>;
}
