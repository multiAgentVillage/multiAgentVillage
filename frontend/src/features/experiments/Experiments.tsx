import { useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, Collapse, Input, InputNumber, Select, Space, Spin, Tag } from 'antd';
import { ApiError, isMockMode } from '../../api/client';
import { createRun, getExperiment, getTemplate, listExperiments, saveExperiment } from '../../api/simulation';
import type { CampusConfig, Experiment } from '../../api/simulation';
import { newRequestId } from '../workbench/event-state';

interface SaveIntent { id: string; name: string; config: CampusConfig; existing: boolean }
interface Pending { save?: SaveIntent; run?: { run_id: string; experiment_id: string }; savedId?: string }
const storageKey = () => `experiment-intent:${isMockMode() ? 'mock' : 'api'}`;
function restore(): Pending {
  try { return JSON.parse(sessionStorage.getItem(storageKey()) ?? '{}') as Pending; } catch { return {}; }
}
function remember(p: Pending) { try { sessionStorage.setItem(storageKey(), JSON.stringify(p)); } catch { /* Keep in memory. */ } }

export function Experiments({ onRun }: { onRun: (id: string) => void }) {
  const client = useQueryClient();
  const template = useQuery({ queryKey: ['template'], queryFn: ({ signal }) => getTemplate(signal) });
  const experiments = useQuery({ queryKey: ['experiments'], queryFn: ({ signal }) => listExperiments(signal) });
  const [pending, setPending] = useState<Pending>(restore);
  const [draft, setDraft] = useState<CampusConfig | undefined>(() => restore().save?.config);
  const [saved, setSaved] = useState<Experiment>();
  const [existing, setExisting] = useState(() => !!restore().save?.existing);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const [message, setMessage] = useState('');
  const [dirty, setDirty] = useState(false);
  const lock = useRef(false);
  const loadingSelection = useRef(0);
  const config = draft ?? template.data?.config;
  const locked = busy || !!pending.save || !!pending.run;
  function update(next: CampusConfig) { setDraft(next); setDirty(true); setMessage(''); }
  function persist(next: Pending) { setPending(next); remember(next); }
  async function select(id: string) {
    const version = ++loadingSelection.current;
    setError(undefined); setMessage(''); setBusy(true);
    try {
      const data = await getExperiment(id);
      if (version !== loadingSelection.current) return;
      setSaved(data); setDraft(data.config); setExisting(true); setDirty(false);
    } catch (e) { setError(e instanceof Error ? e : new Error('实验读取失败')); }
    finally { if (version === loadingSelection.current) setBusy(false); }
  }
  async function save(intent: SaveIntent) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(undefined); persist({ save: intent });
    try {
      const data = await saveExperiment(intent.id, intent.name, intent.config, intent.existing);
      setSaved(data); setDraft(data.config); setExisting(true); setDirty(false);
      persist({ savedId: data.experiment_id }); setMessage('实验已保存，已采用服务端返回的角色 ID。可新建独立运行。');
      void client.invalidateQueries({ queryKey: ['experiments'] });
    } catch (e) {
      setError(e instanceof Error ? e : new Error('保存失败'));
      if (e instanceof ApiError && e.status && e.status < 500) persist({});
    } finally { setBusy(false); lock.current = false; }
  }
  async function newRun(request: { run_id: string; experiment_id: string }) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(undefined); persist({ run: request });
    try {
      const run = await createRun(request);
      persist({ savedId: request.experiment_id });
      await client.invalidateQueries({ queryKey: ['runs'] }); onRun(run.run_id);
    } catch (e) {
      setError(e instanceof Error ? e : new Error('创建失败'));
      if (e instanceof ApiError && e.status && e.status < 500) persist({ savedId: request.experiment_id });
    } finally { setBusy(false); lock.current = false; }
  }
  if (!config && template.isPending) return <Spin description="正在读取固定校园模板…" />;
  const oldSchema = config?.schema_version !== 2;
  return <Space orientation="vertical" size={20} style={{ width: '100%' }}>
    <Card title="实验配置" extra={<Tag>5 地点 · 8 角色 · 固定地图</Tag>}>
      <div className="experiment-toolbar">
        <Select aria-label="打开已保存实验" placeholder="打开已保存实验" style={{ minWidth: 230 }} value={saved?.experiment_id} disabled={locked} onChange={id => void select(id)} options={experiments.data?.items.map(e => ({ value: e.experiment_id, label: e.name }))} />
        <Button disabled={locked || !template.data} onClick={() => { setDraft(structuredClone(template.data!.config)); setSaved(undefined); setExisting(false); setDirty(false); setError(undefined); setMessage(''); persist({}); }}>从固定模板新建</Button>
      </div>
      {(template.isError || experiments.isError) && <Alert type="warning" showIcon title="配置接口暂不可用" description="真实后端需要实现 W2 配置服务；可切换顶部 Mock 演示查看前端流程。" action={<Button onClick={() => { void template.refetch(); void experiments.refetch(); }}>重试</Button>} />}
      {oldSchema && config && <Alert type="info" title="旧 schema=1 实验仅可查看，请从 campus-w2 模板新建。" />}
      {error && <Alert type="error" showIcon title={error.message} description={error instanceof ApiError && error.fields.length ? <ul>{error.fields.map((f, i) => <li key={i}>{f.loc.join(' → ')}：{f.msg}</li>)}</ul> : undefined} />}
      {message && <Alert type="success" showIcon title={message} />}
      {pending.save && !busy && <Alert type="warning" title="上次保存响应尚未确认，内容已锁定。" action={<Button onClick={() => void save(pending.save!)}>重试原保存</Button>} />}
      {pending.run && !busy && <Alert type="warning" title="新建运行响应尚未确认，重试将复用原运行 ID。" action={<Button onClick={() => void newRun(pending.run!)}>重试原创建</Button>} />}
      {config && <fieldset disabled={locked || oldSchema} className="config-fields">
        <label className="field-label" htmlFor="experiment-name">实验名称</label>
        <Input id="experiment-name" value={config.name} maxLength={200} onChange={e => update({ ...config, name: e.target.value })} />
        <p className="muted">配置只影响未来新建的运行，已创建运行保留独立快照。日程时间单位为仿真毫秒。</p>
        <Collapse items={config.agents.map((agent, index) => ({ key: agent.agent_id, label: `${agent.name} · ${config.locations.find(l => l.location_id === agent.initial_location_id)?.name ?? agent.initial_location_id}`, children: <div className="agent-config">
          <label>简介<Input.TextArea aria-label={`${agent.name}简介`} rows={2} value={agent.biography} onChange={e => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, biography: e.target.value } : a) })} /></label>
          <label>兴趣（以逗号分隔）<Input aria-label={`${agent.name}兴趣`} value={agent.interests.join('，')} onChange={e => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, interests: e.target.value.split(/[,，]/) } : a) })} /></label>
          <label>目标（以逗号分隔）<Input aria-label={`${agent.name}目标`} value={agent.goals.join('，')} onChange={e => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, goals: e.target.value.split(/[,，]/) } : a) })} /></label>
          <label>起点<Select aria-label={`${agent.name}起点`} value={agent.initial_location_id} disabled={locked || oldSchema} options={config.locations.map(l => ({ value: l.location_id, label: l.name }))} onChange={value => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, initial_location_id: value } : a) })} /></label>
          <div className="schedule-editor"><strong>简化日程</strong>{agent.schedule.map((item, j) => <div className="schedule-row" key={item.schedule_id}>
            <InputNumber aria-label={`${agent.name}日程${j + 1}时间（毫秒）`} min={0} precision={0} value={item.at_sim_time_ms} disabled={locked || oldSchema} onChange={value => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, schedule: a.schedule.map((s, k) => k === j ? { ...s, at_sim_time_ms: value ?? 0 } : s) } : a) })} />
            <Select aria-label={`${agent.name}日程${j + 1}目标`} value={item.target_location_id} disabled={locked || oldSchema} options={config.locations.map(l => ({ value: l.location_id, label: l.name }))} onChange={value => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, schedule: a.schedule.map((s, k) => k === j ? { ...s, target_location_id: value } : s) } : a) })} />
            <Button disabled={locked || oldSchema} onClick={() => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, schedule: a.schedule.filter((_, k) => k !== j) } : a) })}>移除</Button>
          </div>)}<Button disabled={locked || oldSchema} onClick={() => update({ ...config, agents: config.agents.map((a, i) => i === index ? { ...a, schedule: [...a.schedule, { schedule_id: `schedule-${newRequestId()}`, at_sim_time_ms: 0, target_location_id: a.initial_location_id }] } : a) })}>添加日程</Button></div>
        </div> }))} />
        <div className="activity-summary">{config.activities.map(a => <Tag key={a.activity_id}>{a.name} · {a.starts_at_ms / 1000}–{a.ends_at_ms / 1000} 秒 · 仅展示</Tag>)}</div>
      </fieldset>}
      <Space wrap className="experiment-actions">
        <Button type="primary" disabled={!config || oldSchema || locked || !config.name.trim()} loading={busy} onClick={() => { if (config) void save({ id: saved?.experiment_id ?? `exp-${newRequestId()}`, name: config.name, config: structuredClone(config), existing }); }}>保存实验</Button>
        <Button disabled={!saved || dirty || oldSchema || locked} onClick={() => void newRun({ run_id: `run-${newRequestId()}`, experiment_id: saved!.experiment_id })}>新建运行</Button>
        {dirty && <span className="muted">请先保存修改</span>}
      </Space>
    </Card>
  </Space>;
}
