import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, Dropdown, Form, Input, Select, Space, Tabs, Tag, Typography } from 'antd';
import type { MenuProps } from 'antd';
import { useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import type { FieldError } from '../../api/client';
import {
  createExperiment,
  createRun,
  getExperiment,
  getTemplate,
  getV3Template,
  listExperiments,
  replaceExperiment,
} from '../../api/experiments';
import type { Experiment, ExperimentCreation, RunCreation } from '../../api/experiments';
import { experimentInput, makeDraft, type AgentDraft, type EditorDraft } from './experiment-draft';
import { campusTime, retimeActivity, simulationTime } from './campus-time';
import type { CampusClock, RunSummary } from '../../api/simulation';
import { newRequestId } from './event-state';
import { ObjectSettingsEditor } from '../world-objects/ObjectSettingsEditor';
import { AVAILABLE_SPRITE_OPTIONS } from './map/asset-registry';
import { readSession, writeSession } from './session';

const createExperimentKey = 'campus-w2-create-experiment';
const createRunKey = 'campus-w2-create-run';

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : '暂时无法完成操作。';
}

function uncertain(error: unknown) {
  return !(error instanceof ApiError) || error.status === undefined || error.status >= 500;
}

export function ExperimentEditor({ onRunCreated }: { onRunCreated: (run: RunSummary) => void }) {
  const client = useQueryClient();
  const experiments = useQuery({ queryKey: ['experiments'], queryFn: ({ signal }) => listExperiments(signal) });
  const [createAttempt, setCreateAttempt] = useState(() => readSession<ExperimentCreation>(createExperimentKey));
  const [runAttempt, setRunAttempt] = useState(() => readSession<RunCreation>(createRunKey));
  const [draft, setDraft] = useState<EditorDraft | undefined>(() => createAttempt
    ? makeDraft(createAttempt.config, createAttempt.name) : undefined);
  const [selectedId, setSelectedId] = useState(runAttempt?.experiment_id);
  const [agentIndex, setAgentIndex] = useState(0);
  const [busy, setBusy] = useState<'read' | 'save' | 'run' | undefined>();
  const [dirty, setDirty] = useState(Boolean(createAttempt));
  const [message, setMessage] = useState<{ text: string; type: 'success' | 'error' | 'warning' }>();
  const [fieldErrors, setFieldErrors] = useState<FieldError[]>([]);
  const inFlight = useRef(false);

  function showError(error: unknown) {
    const fields = error instanceof ApiError ? error.fields : [];
    setFieldErrors(fields);
    const agentError = fields.find((field) => field.loc[2] === 'agents' && typeof field.loc[3] === 'number');
    if (agentError) setAgentIndex(Number(agentError.loc[3]));
    setMessage({ text: errorMessage(error), type: 'error' });
  }

  function fieldError(...path: (string | number)[]) {
    return fieldErrors.find((item) => {
      const field = item.loc.slice(item.loc[1] === 'config' ? 2 : 1);
      return path.every((part, index) => part === field[index]);
    })?.msg;
  }

  function begin(op: 'read' | 'save' | 'run') {
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(op);
    setMessage(undefined);
    setFieldErrors([]);
    return true;
  }

  function end() {
    inFlight.current = false;
    setBusy(undefined);
  }

  function populate(experiment: Experiment, selectedAgentIndex = 0) {
    setSelectedId(experiment.experiment_id);
    setAgentIndex(selectedAgentIndex);
    setDirty(false);
    if (experiment.config.schema_version === 2 || experiment.config.schema_version === 3) {
      setDraft(makeDraft(experiment.config, experiment.name, experiment.experiment_id));
    } else {
      setDraft(undefined);
      setMessage({ text: '旧版实验仅供查看。使用校园模板可创建新的规则实验。', type: 'warning' });
    }
  }

  async function openTemplate(
    kind: 'tsinghua17_hybrid' | 'tsinghua17' | 'v3-town25' | 'v3-hybrid' | 'v3' | 'w2' = 'tsinghua17_hybrid',
  ) {
    if (!begin('read')) return;
    try {
      const template = kind === 'tsinghua17_hybrid'
        ? await getV3Template('tsinghua17_hybrid')
        : kind === 'tsinghua17'
          ? await getV3Template('tsinghua17')
          : kind === 'v3-town25'
            ? await getV3Template('town25')
            : kind === 'v3-hybrid'
              ? await getV3Template('demo8_hybrid')
              : kind === 'v3'
                ? await getV3Template('demo8')
                : await getTemplate();
      setDraft(makeDraft(template.config, template.name));
      setSelectedId(undefined);
      setAgentIndex(0);
      setDirty(true);
    } catch (error) { showError(error); } finally { end(); }
  }

  async function openExperiment(id: string) {
    if (!begin('read')) return;
    try { populate(await getExperiment(id)); } catch (error) { showError(error); } finally { end(); }
  }

  function rememberExperiment(attempt?: ExperimentCreation) {
    setCreateAttempt(attempt);
    writeSession(createExperimentKey, attempt);
  }

  async function save() {
    if (!draft || !begin('save')) return;
    try {
      let experiment: Experiment;
      if (draft.experimentId) {
        experiment = await replaceExperiment(draft.experimentId, experimentInput(draft));
      } else {
        const attempt = createAttempt ?? { ...experimentInput(draft), experiment_id: newRequestId() };
        rememberExperiment(attempt);
        experiment = await createExperiment(attempt);
      }
      rememberExperiment();
      populate(experiment, agentIndex);
      void client.invalidateQueries({ queryKey: ['experiments'] });
      setMessage({ text: '实验已保存。新运行将使用这份配置。', type: 'success' });
    } catch (error) {
      showError(error);
      if (!uncertain(error)) rememberExperiment();
    } finally { end(); }
  }

  function rememberRun(attempt?: RunCreation) {
    setRunAttempt(attempt);
    writeSession(createRunKey, attempt);
  }

  async function launch() {
    const attempt = runAttempt ?? (draft?.experimentId ? {
      experiment_id: draft.experimentId, run_id: newRequestId(),
    } : undefined);
    if (!attempt || !begin('run')) return;
    rememberRun(attempt);
    try {
      const run = await createRun(attempt);
      rememberRun();
      onRunCreated(run);
      setMessage({ text: '运行已创建，选择下方的「校验配置」开始。', type: 'success' });
    } catch (error) {
      showError(error);
      if (!uncertain(error)) rememberRun();
    } finally { end(); }
  }

  function updateAgent(patch: Partial<AgentDraft>) {
    setDraft((current) => current && { ...current, agents: current.agents.map((agent, index) =>
      index === agentIndex ? { ...agent, ...patch } : agent) });
    setDirty(true);
  }

  const clock = draft?.config.schema_version === 3 ? draft.config.campus_clock : null;
  function changeClock(next: CampusClock) {
    if (!clock || !draft || draft.config.schema_version !== 3 || next.start_at.length !== 16
      || !Number.isInteger(next.time_multiplier) || next.time_multiplier < 1 || next.time_multiplier > 120) return;
    const activities = draft.config.activities.map(item => retimeActivity(item, clock, next));
    const agents = draft.agents.map(a => ({ ...a, schedule: a.schedule.map(s => ({
      ...s, at_sim_time_ms: s.at_sim_time_ms === null ? null : simulationTime(next, campusTime(clock, s.at_sim_time_ms)),
    })) }));
    if (activities.some(a => a.starts_at_ms < 0) || agents.some(a => a.schedule.some(s => (s.at_sim_time_ms ?? 0) < 0))) {
      setMessage({ type: 'warning', text: '已有活动或日程早于新起始时间，请先调整安排。' });
      return;
    }
    setDraft({ ...draft, agents, config: { ...draft.config, campus_clock: next, activities } });
    setDirty(true);
  }
  const locked = Boolean(busy || createAttempt || runAttempt);
  const agent = draft?.agents[agentIndex];
  const locationOptions = draft?.config.locations.map(({ location_id, name }) => ({ value: location_id, label: name }));
  const agentError = (...path: (string | number)[]) => fieldError('agents', agentIndex, ...path);

  const v3MapId = draft?.config.schema_version === 3 ? draft.config.map_id : undefined;
  const isV3 = Boolean(v3MapId);
  const playerIndex = draft?.agents.findIndex(item => item.tier === 'player') ?? -1;
  function togglePlayer() {
    if (!draft || draft.config.schema_version !== 3) return;
    if (playerIndex >= 0) {
      setDraft({ ...draft, agents: draft.agents.filter(item => item.tier !== 'player') });
      setAgentIndex(0);
    } else {
      const spawn = draft.config.locations.find(l => l.location_id === 'dorm-303-beds')?.location_id
        ?? draft.agents[0].initial_location_id;
      const player: AgentDraft = {
        agent_id: newRequestId(), tier: 'player', name: '新同学', initial_location_id: spawn,
        sprite_key: 'student-18', biography: '由玩家控制的校园来访者', initial_memories: '',
        interests: '', goals: '', schedule: [],
      };
      setDraft({ ...draft, agents: [...draft.agents, player] });
      setAgentIndex(draft.agents.length);
    }
    setDirty(true);
  }
  const morePresetItems: MenuProps['items'] = [
    { key: 'v3-town25', label: '25 人校园小镇（campus-grid-v1 · 混合）' },
    { key: 'v3-hybrid', label: '8 人经典混合演示（campus-grid-v1）' },
    { key: 'v3', label: '8 人经典纯规则模板（campus-grid-v1）' },
    { type: 'divider' },
    { key: 'w2', label: 'W2 经典节点图模板' },
  ];

  return (
    <Card
      title="实验配置"
      extra={v3MapId ? <Tag color="cyan">v3 格子地图 · {v3MapId}</Tag> : draft ? <Tag>W2 规则模板</Tag> : undefined}
      className="experiment-card"
    >
      <div className="experiment-toolbar">
        <Button
          type="primary"
          data-testid="new-tsinghua17-hybrid-experiment"
          onClick={() => void openTemplate('tsinghua17_hybrid')}
          disabled={locked}
        >
          新建清华园 17 人混合
        </Button>
        <Button
          data-testid="new-tsinghua17-experiment"
          onClick={() => void openTemplate('tsinghua17')}
          disabled={locked}
        >
          清华园 17 人纯规则
        </Button>
        <Dropdown
          disabled={locked}
          trigger={['click']}
          menu={{
            items: morePresetItems,
            onClick: ({ key }) => {
              if (key === 'v3-town25' || key === 'v3-hybrid' || key === 'v3' || key === 'w2') {
                void openTemplate(key);
              }
            },
          }}
        >
          <Button data-testid="more-presets-dropdown" disabled={locked}>
            更多地图与预设 ▾
          </Button>
        </Dropdown>
        <Select
          id="experiment-select"
          aria-label="选择实验"
          placeholder="打开已保存的实验"
          value={selectedId}
          virtual={false}
          className="experiment-saved-select"
          disabled={locked}
          loading={experiments.isPending}
          onChange={(id) => void openExperiment(id)}
          options={experiments.data?.items.map((experiment) => ({
            value: experiment.experiment_id,
            label: experiment.name,
          }))}
        />
      </div>
      {experiments.isError && <Alert className="editor-feedback" type="error" title="无法读取实验列表" description={experiments.error.message}
        action={<Button onClick={() => void experiments.refetch()}>重新获取</Button>} />}
      {message && <Alert className="editor-feedback" data-testid="experiment-feedback" showIcon type={message.type} title={message.text}
        description={fieldErrors.length > 0 && <ul className="field-error-list">
          {fieldErrors.map((error, index) => <li key={index}>{error.loc.slice(1).join(' / ')} · {error.msg}</li>)}
        </ul>} />}
      {runAttempt && !busy && <Alert className="editor-feedback" type="warning" showIcon title="创建结果尚未确认"
        description="重试会复用本次运行标识。"
        action={<Button data-testid="retry-create-run" onClick={() => void launch()}>重试创建运行</Button>} />}
      {createAttempt && !busy && <Alert className="editor-feedback" type="warning" showIcon title="保存结果尚未确认"
        description="重试会复用原实验标识和配置。" />}
      {draft && agent && <Form layout="vertical" className="experiment-editor" data-testid="experiment-editor"
        onFinish={() => void save()}>
        <Form.Item label="实验名称" htmlFor="experiment-name" help={fieldError('name')}
          validateStatus={fieldError('name') ? 'error' : undefined}>
          <Input id="experiment-name" data-testid="experiment-name" value={draft.name} disabled={locked}
            onChange={(event) => { const name = event.target.value; setDraft({ ...draft, name }); setDirty(true); }} />
        </Form.Item>
        {draft.config.schema_version === 3 && (
          <Form.Item label="玩家角色" extra="额外加入一位玩家。可在角色列表修改姓名、外观和出生地点。">
            <Space wrap>
              <Button data-testid="toggle-player" disabled={locked || (playerIndex < 0 && draft.agents.length >= 50)}
                onClick={togglePlayer}>{playerIndex < 0 ? '加入独立玩家' : '移除玩家'}</Button>
              {playerIndex >= 0 && <Button type="link" onClick={() => setAgentIndex(playerIndex)}>
                编辑玩家 · {draft.agents[playerIndex].name}
              </Button>}
            </Space>
          </Form.Item>
        )}
        {draft.config.schema_version === 3 && (
          <ObjectSettingsEditor value={draft.config.world_objects} disabled={Boolean(locked)}
            onChange={world_objects => {
              if (draft.config.schema_version !== 3) return;
              setDraft({ ...draft, config: { ...draft.config, world_objects } });
              setDirty(true);
            }} />
        )}
        {draft.config.schema_version === 3 && (
          <div className="editor-fields">
            {clock && <>
              <Form.Item label="校园起始时间">
                <Input type="datetime-local" value={clock.start_at} disabled={locked}
                  onChange={event => changeClock({ ...clock, start_at: event.target.value })} />
              </Form.Item>
              <Form.Item label="校园倍率（1–120）">
                <Input type="number" min={1} max={120} disabled={locked} value={clock.time_multiplier}
                  onChange={event => changeClock({ ...clock, time_multiplier: Number(event.target.value) })} />
              </Form.Item>
              <Typography.Paragraph type="secondary">
                {draft.config.activities.map(a => <span key={a.activity_id}>{a.name} {campusTime(clock, a.starts_at_ms).replace('T', ' ')}–{campusTime(clock, a.ends_at_ms).replace('T', ' ')}<br /></span>)}
              </Typography.Paragraph>
              {draft.config.simulation_mode === 'hybrid' && draft.config.budget.max_output_tokens_per_call < 2048 &&
                <Alert type="warning" message="输出上限低于 2048 Token，较长规划可能被截断。" />}
            </>}
            <Form.Item label="决策模式" htmlFor="v3-simulation-mode" help={fieldError('simulation_mode')}>
              <Select
                id="v3-simulation-mode"
                data-testid="v3-simulation-mode"
                value={draft.config.simulation_mode}
                disabled={locked}
                virtual={false}
                options={[
                  { value: 'hybrid', label: '混合模型模式（hybrid · 支持对话/记忆/自主决策）' },
                  { value: 'rule', label: '纯规则模式（rule · 零模型调用）' },
                ]}
                onChange={(simulation_mode: 'rule' | 'hybrid') => {
                  if (draft.config.schema_version !== 3) return;
                  setDraft({ ...draft, config: { ...draft.config, simulation_mode } });
                  setDirty(true);
                }}
              />
            </Form.Item>
            <Form.Item label="模型请求预算上限（次）" htmlFor="v3-budget-max-requests" help={fieldError('budget', 'max_model_requests')}>
              <Input
                id="v3-budget-max-requests"
                data-testid="v3-budget-max-requests"
                type="number"
                min={0}
                max={100000}
                value={draft.config.budget.max_model_requests}
                disabled={locked}
                onChange={(event) => {
                  if (draft.config.schema_version !== 3) return;
                  const parsed = Math.max(0, Math.min(100000, Number(event.target.value) || 0));
                  setDraft({
                    ...draft,
                    config: {
                      ...draft.config,
                      budget: { ...draft.config.budget, max_model_requests: parsed },
                    },
                  });
                  setDirty(true);
                }}
              />
            </Form.Item>
          </div>
        )}
        {draft.agents.length > 10 && (
          <Form.Item label={`快速跳转角色（共 ${draft.agents.length} 名）`} htmlFor="editor-agent-jump">
            <Select
              id="editor-agent-jump"
              data-testid="editor-agent-jump"
              showSearch
              optionFilterProp="label"
              value={agentIndex}
              disabled={locked}
              virtual={false}
              onChange={(index: number) => setAgentIndex(index)}
              options={draft.agents.map((item, index) => ({
                value: index,
                label: `${item.name}（${item.tier === 'player' ? '玩家' : item.tier === 'background' ? '背景' : '核心'} · ${item.agent_id}）`,
              }))}
            />
          </Form.Item>
        )}
        <Tabs activeKey={String(agentIndex)} onChange={(key) => setAgentIndex(Number(key))}
          items={draft.agents.map((item, index) => ({
            key: String(index),
            label: (
              <span data-testid={`edit-agent-${item.name}`}>
                {item.name}
                {item.tier === 'player' ? ' · 玩家' : isV3 && item.tier === 'core' ? ' ★' : ''}
              </span>
            ),
          }))} />
        <div className="editor-fields">
          {agent.tier === 'player' && (
            <Form.Item label="玩家姓名" htmlFor="player-name" help={agentError('name')}>
              <Input id="player-name" value={agent.name} maxLength={24} disabled={locked}
                onChange={event => updateAgent({ name: event.target.value })} />
            </Form.Item>
          )}
          <Form.Item label="简介" htmlFor="agent-biography" help={agentError('biography')}>
            <Input.TextArea id="agent-biography" value={agent.biography} disabled={locked} autoSize={{ minRows: 2 }}
              onChange={(event) => updateAgent({ biography: event.target.value })} />
          </Form.Item>
          <Form.Item label="初始地点" htmlFor="agent-initial-location" help={agentError('initial_location_id')}>
            <Select id="agent-initial-location" value={agent.initial_location_id} options={locationOptions} disabled={locked} virtual={false}
              onChange={(initial_location_id) => updateAgent({ initial_location_id })} />
          </Form.Item>
          {isV3 && (
            <>
              <Form.Item label="角色像素外观" htmlFor="agent-sprite-key" help={agentError('sprite_key')}>
                <Select
                  id="agent-sprite-key"
                  value={agent.sprite_key ?? 'default'}
                  options={AVAILABLE_SPRITE_OPTIONS}
                  disabled={locked}
                  virtual={false}
                  onChange={(sprite_key) => updateAgent({ sprite_key })}
                />
              </Form.Item>
              <Form.Item label="角色层级" htmlFor="agent-tier" help={agentError('tier')}>
                <Select
                  id="agent-tier"
                  data-testid="agent-tier"
                  value={agent.tier === 'player' ? '玩家（手动控制）' : agent.tier ?? 'core'}
                  disabled={locked || agent.tier === 'player'}
                  virtual={false}
                  options={[
                    { value: 'core', label: '核心角色（core · 全程模型感知与自主行动）' },
                    { value: 'background', label: '背景角色（background · 日常规则，被搭话/定向通知升级模型）' },
                  ]}
                  onChange={(tier: 'core' | 'background') => updateAgent({ tier })}
                />
              </Form.Item>
              <Form.Item label="初始记忆（每行一条，开局注入信息差线索）" htmlFor="agent-initial-memories" help={agentError('initial_memories')}>
                <Input.TextArea
                  id="agent-initial-memories"
                  data-testid="agent-initial-memories"
                  value={agent.initial_memories}
                  disabled={locked}
                  autoSize={{ minRows: 2 }}
                  onChange={(event) => updateAgent({ initial_memories: event.target.value })}
                />
              </Form.Item>
            </>
          )}
          <Form.Item label="兴趣（每行一项）" htmlFor="agent-interests" help={agentError('interests')}>
            <Input.TextArea id="agent-interests" value={agent.interests} disabled={locked} autoSize={{ minRows: 2 }}
              onChange={(event) => updateAgent({ interests: event.target.value })} />
          </Form.Item>
          <Form.Item label="目标（每行一项）" htmlFor="agent-goals" help={agentError('goals')}>
            <Input.TextArea id="agent-goals" value={agent.goals} disabled={locked} autoSize={{ minRows: 2 }}
              onChange={(event) => updateAgent({ goals: event.target.value })} />
          </Form.Item>
        </div>
        <Typography.Title level={5}>角色日程</Typography.Title>
        {!agent.schedule.length && <Typography.Paragraph type="secondary">该角色没有日程。</Typography.Paragraph>}
        {agent.schedule.map((item, index) => (
          <div className="schedule-row" key={item.schedule_id ?? `new-${index}`}>
            <Form.Item label={clock ? '校园出发时间' : '出发时间（仿真毫秒）'} htmlFor={`schedule-time-${index}`}
              help={agentError('schedule', index, 'at_sim_time_ms')} validateStatus={agentError('schedule', index, 'at_sim_time_ms') ? 'error' : undefined}>
              <Input id={`schedule-time-${index}`} data-testid={`schedule-time-${index}`} type={clock ? 'datetime-local' : 'number'}
                min={clock?.start_at} value={clock && item.at_sim_time_ms != null ? campusTime(clock, item.at_sim_time_ms) : item.at_sim_time_ms ?? ''} disabled={locked}
                onChange={(event) => {
                  const value = event.target.value;
                  updateAgent({ schedule: agent.schedule.map((row, i) => i === index ? { ...row, at_sim_time_ms: value === '' ? null : clock ? simulationTime(clock, value) : Number(value) } : row) });
                }} />
            </Form.Item>
            <Form.Item label="目的地" htmlFor={`schedule-target-${index}`}
              help={agentError('schedule', index, 'target_location_id')} validateStatus={agentError('schedule', index, 'target_location_id') ? 'error' : undefined}>
              <Select id={`schedule-target-${index}`} value={item.target_location_id} options={locationOptions} disabled={locked} virtual={false}
                onChange={(target_location_id) => updateAgent({ schedule: agent.schedule.map((row, i) => i === index ? { ...row, target_location_id } : row) })} />
            </Form.Item>
            <Button className="schedule-remove" aria-label={`删除日程 ${index + 1}`} disabled={locked}
              onClick={() => updateAgent({ schedule: agent.schedule.filter((_, i) => i !== index) })}>删除</Button>
          </div>
        ))}
        <Space wrap>
          <Button data-testid="schedule-add" disabled={locked || agent.tier === 'player'} onClick={() => updateAgent({ schedule: [
            ...agent.schedule, { schedule_id: null, at_sim_time_ms: 0, target_location_id: agent.initial_location_id },
          ] })}>添加日程</Button>
          <Button data-testid="save-experiment" type="primary" htmlType="submit" loading={busy === 'save'} disabled={Boolean(runAttempt || busy)}>
            {createAttempt ? '重试保存原请求' : '保存实验'}
          </Button>
          <Button data-testid="create-run" loading={busy === 'run'} disabled={locked || dirty || !draft.experimentId}
            onClick={() => void launch()}>创建运行</Button>
        </Space>
      </Form>}
    </Card>
  );
}
