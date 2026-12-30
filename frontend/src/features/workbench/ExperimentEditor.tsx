import { ModelSettings, usePersonal } from './PersonalModel';
import { ActivityEditor } from './ActivityEditor';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Dropdown, Form, Input, Select, Space, Tabs, Tooltip, Typography } from 'antd';
import type { MenuProps } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { READ_ONLY_REASON } from '../../api/access-mode';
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
import {
  changeDecisionSettings,
  limitTeacherDraft,
  memoryControl,
  createNewAgentDraft,
  experimentInput,
  makeDraft,
  maxAgentsForConfig,
  MAX_RELATIONSHIPS_PER_AGENT,
  MAX_RELATIONSHIP_TEXT_CHARS,
  nextRelationshipRowKey,
  pickInitialLocationForNewAgent,
  removeAgentFromDraft,
  syncRelationshipToPeer,
  type AgentDraft,
  type EditorDraft,
} from './experiment-draft';
import { campusTime, retimeActivity, simulationTime } from './campus-time';
import type { CampusClock, RunSummary } from '../../api/simulation';
import { newRequestId } from './event-state';
import { ObjectSettingsEditor } from '../world-objects/ObjectSettingsEditor';
import { resolveMapSkinConfig, spritePortraitStyle, resolveSpriteSheetSpec, AVAILABLE_SPRITE_OPTIONS } from './map/asset-registry';
import { readSession, writeSession } from './session';
import { useAccessMode } from './useAccessMode';

const createExperimentKey = 'campus-w2-create-experiment';
const createRunKey = 'campus-w2-create-run';

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : '暂时无法完成操作。';
}

function uncertain(error: unknown) {
  return !(error instanceof ApiError) || error.status === undefined || error.status >= 500;
}

export function ExperimentEditor({ onRunCreated, onDirty }: { onDirty: {current:boolean}; onRunCreated: (run: RunSummary) => void }) {
  const { readOnly, teacher, loaded: accessLoaded } = useAccessMode();
  const requestCeiling = teacher?.max_requests ?? 100000;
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
  const [pendingKey,changeKey]=useState(false);
  const [override, setOverride] = useState<boolean>();
  const intentKey = 'campus-prefer-personal';
  function toggle(value: boolean) {
    setOverride(value);
    if (!value) changeKey(false);
    writeSession(intentKey, value || undefined);
  }

  const hybrid=draft?.config.schema_version===3&&draft.config.simulation_mode==='hybrid';
  const exceedsLimit = teacher && draft?.config.schema_version === 3 && hybrid &&
    (requestCeiling === 0 || draft.config.budget.max_model_requests > requestCeiling);
  const model=usePersonal(hybrid && !teacher && !readOnly);
  const personal = !teacher && (override ?? (!!model.session?.preset || !!readSession<boolean>(intentKey)));
  useEffect(() => {
    if (hybrid && model.session?.configured && override !== false) writeSession(intentKey, true);
  }, [hybrid, model.session?.configured, override]);
  const [showTemplates, setShowTemplates] = useState(false);
  const [tab, changeTab]=useState('实验设置');
  useEffect(()=>{onDirty.current=dirty},[dirty,onDirty]);
  const inFlight = useRef(false);

  function showError(error: unknown) {
    const fields = error instanceof ApiError ? error.fields : [];
    setFieldErrors(fields);
    const agentError = fields.find((field) => field.loc[2] === 'agents' && typeof field.loc[3] === 'number');
    if (agentError) {changeTab('人物管理'); setAgentIndex(Number(agentError.loc[3]))}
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

  function populate(experiment: Experiment, selectedAgentIndex = 0, justSaved = false) {
    setShowTemplates(false);
    setSelectedId(experiment.experiment_id);
    setAgentIndex(selectedAgentIndex);
    setDirty(false);
    if (experiment.config.schema_version === 2 || experiment.config.schema_version === 3) {
      const copy = Boolean(teacher && !justSaved);
      setDraft(limitTeacherDraft(makeDraft(experiment.config, experiment.name,
        copy ? undefined : experiment.experiment_id), teacher?.max_requests));
      if (copy) setDirty(true);
    } else {
      setDraft(undefined);
      setMessage({ text: '旧版实验仅供查看。使用校园模板可创建新的规则实验。', type: 'warning' });
    }
  }

  async function openTemplate(
    kind: 'tsinghua17_hybrid' | 'tsinghua17' | 'v3-town25' | 'v3-hybrid' | 'v3' | 'w2' = 'tsinghua17_hybrid',
  ) {
    if ((!readOnly && dirty && !confirm('放弃当前修改并打开其他配置？')) || !begin('read')) return;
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
      setDraft(limitTeacherDraft(makeDraft(template.config, template.name), teacher?.max_requests));
      changeTab('实验设置');
      setShowTemplates(false);
      setSelectedId(undefined);
      setAgentIndex(0);
      setDirty(!readOnly);
    } catch (error) { showError(error); } finally { end(); }
  }

  async function openExperiment(id: string) {
    if ((!readOnly && dirty && !confirm('放弃当前修改并打开其他配置？')) || !begin('read')) return;
    try { populate(await getExperiment(id)); } catch (error) { showError(error); } finally { end(); }
  }

  function rememberExperiment(attempt?: ExperimentCreation) {
    setCreateAttempt(attempt);
    writeSession(createExperimentKey, attempt);
  }

  async function save() {
    if (readOnly || exceedsLimit || !draft || !begin('save')) return;
    try {
      let experiment: Experiment;
      if (draft.experimentId && !teacher) {
        experiment = await replaceExperiment(draft.experimentId, experimentInput(draft));
      } else {
        const attempt = createAttempt ?? { ...experimentInput(draft), experiment_id: newRequestId() };
        rememberExperiment(attempt);
        experiment = await createExperiment(attempt);
      }
      rememberExperiment();
      populate(experiment, agentIndex, true);
      void client.invalidateQueries({ queryKey: ['experiments'] });
      setMessage({ text: '实验已保存。新运行将使用这份配置。', type: 'success' });
      return experiment;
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
    if (readOnly || exceedsLimit) return;
    if(!runAttempt&&hybrid&&!teacher&&(model.pending||model.failed||(personal&&(pendingKey||!model.presets?.enabled||!model.session?.configured)))){
      changeTab('实验设置');setMessage({type:'warning',text:'请确认模型服务及个人密钥配置。'});return;
    }
    const saved = !runAttempt && (dirty || !draft?.experimentId) ? await save() : undefined;
    if(!runAttempt && (dirty || !draft?.experimentId) && !saved)return;
    const experimentId=saved?.experiment_id ?? draft?.experimentId;
    const attempt = runAttempt ?? (experimentId ? {
      personal:hybrid&&personal&&model.session?{preset:model.session.preset,version:model.session.version}:undefined,
      experiment_id: experimentId, run_id: newRequestId(),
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
    if (readOnly) return;
    setDraft((current) => current && { ...current, agents: current.agents.map((agent, index) =>
      index === agentIndex ? { ...agent, ...patch } : agent) });
    setDirty(true);
  }

  function addRelationship() {
    if (readOnly || !draft) return;
    const current = draft.agents[agentIndex];
    if (!current || current.relationships.length >= MAX_RELATIONSHIPS_PER_AGENT) return;
    const used = new Set(current.relationships.map((row) => row.target));
    const nextPeer = draft.agents.find((peer, idx) => idx !== agentIndex && !used.has(peer.agent_id));
    if (!nextPeer) return;
    updateAgent({
      relationships: [
        ...current.relationships,
        { key: nextRelationshipRowKey(), target: nextPeer.agent_id, description: '' },
      ],
    });
  }

  function syncRelationship(targetKey: string, description: string) {
    if (readOnly || !draft) return;
    const result = syncRelationshipToPeer(draft, agentIndex, targetKey, description);
    if (result.status === 'added' || result.status === 'updated') {
      setDraft(result.nextDraft);
      setDirty(true);
      setMessage({
        type: 'success',
        text: `已将该关系同步给「${result.peerName}」，可在对方人物页中调整称呼或视角。`,
      });
    } else if (result.status === 'limit') {
      setMessage({
        type: 'warning',
        text: `「${result.peerName}」的人际关系已达上限（${MAX_RELATIONSHIPS_PER_AGENT} 条），未能同步。`,
      });
    }
  }

  const playerIndex = draft?.agents.findIndex(item => item.tier === 'player') ?? -1;
  // Keep the 18-bed limit. Other v3 maps support their existing AI roster plus one player.
  const reservedBed = draft?.config.schema_version === 3 && draft.config.map_id === 'tsinghua-grid-v1';
  const maxAgents = draft ? maxAgentsForConfig(draft.config, playerIndex >= 0) : null;
  const playerLimit = draft ? maxAgentsForConfig(draft.config, true) : null;
  const playerFull = !!draft && playerIndex < 0 && playerLimit !== null && draft.agents.length >= playerLimit;
  const lastHost = playerIndex >= 0 && draft?.agents.length === 2 && agentIndex !== playerIndex
    && draft.config.schema_version === 3 && draft.config.activities.some(a => a.activity_type === 'hosted');
  function addAgent() {
    if (readOnly || !draft || maxAgents === null || draft.agents.length >= maxAgents) return;
    const created = createNewAgentDraft(draft, AVAILABLE_SPRITE_OPTIONS.map((item) => item.value));
    const nextIndex = draft.agents.length;
    setDraft({ ...draft, agents: [...draft.agents, created] });
    setAgentIndex(nextIndex);
    setDirty(true);
    setMessage(undefined);
  }

  function removeCurrentAgent() {
    if (readOnly || !draft || maxAgents === null || draft.agents.length <= 1 || lastHost) return;
    const current = draft.agents[agentIndex];
    if (!current) return;
    const hosted = draft.config.schema_version === 3
      ? draft.config.activities.filter((item) => item.activity_type === 'hosted' && item.host_agent_id === current.agent_id)
      : [];
    const promptText = hosted.length
      ? `确定移除「${current.name}」？该人物担任 ${hosted.map((a) => `「${a.name}」`).join('、')} 的主持人，移除后将自动改派给其余首位 AI 人物。`
      : `确定移除人物「${current.name}」？`;
    if (!confirm(promptText)) return;
    const result = removeAgentFromDraft(draft, agentIndex);
    if (!result) return;
    setDraft(result.nextDraft);
    setAgentIndex(result.nextIndex);
    setDirty(true);
    if (result.reassignedActivities.length && result.fallbackHostName) {
      setMessage({
        type: 'warning',
        text: `已移除「${current.name}」，原主持活动（${result.reassignedActivities.join('、')}）已改派给「${result.fallbackHostName}」。`,
      });
    } else {
      setMessage(undefined);
    }
  }

  const clock = draft?.config.schema_version === 3 ? draft.config.campus_clock : null;
  function changeClock(next: CampusClock) {
    if (readOnly || !clock || !draft || draft.config.schema_version !== 3 || next.start_at.length !== 16
      || !Number.isInteger(next.time_multiplier) || next.time_multiplier < 1 || next.time_multiplier > 120) return;
    const activities = draft.config.activities.map(item => retimeActivity(item, clock, next, !draft.experimentId));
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
  const readLocked = Boolean(busy || createAttempt || runAttempt);
  const writeLocked = readOnly || readLocked;
  const memory = draft && memoryControl(draft, writeLocked);
  const agent = draft?.agents[agentIndex];
  const locationOptions = draft?.config.locations.map(({ location_id, name }) => ({ value: location_id, label: name }));
  const agentError = (...path: (string | number)[]) => fieldError('agents', agentIndex, ...path);

  const v3MapId = draft?.config.schema_version === 3 ? draft.config.map_id : undefined;
  const isV3 = Boolean(v3MapId);
  function togglePlayer() {
    if (!draft || draft.config.schema_version !== 3) return;
    if (writeLocked || !accessLoaded || playerFull) return;
    if (playerIndex >= 0) {
      const result = removeAgentFromDraft(draft, playerIndex);
      if (!result) return;
      setDraft(result.nextDraft);
      setAgentIndex(result.nextIndex);
    } else {
      const spawn = reservedBed ? pickInitialLocationForNewAgent(draft) : draft.agents[0].initial_location_id;
      const player: AgentDraft = {
        agent_id: newRequestId(), tier: 'player', name: '新同学', initial_location_id: spawn,
        sprite_key: 'student-18', biography: '由玩家控制的校园来访者', initial_memories: '',
        interests: '', goals: '', schedule: [], relationships: [],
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

  const pond = resolveMapSkinConfig('tsinghua-grid-v1')?.pond;
  return (
    <div className={'config-center'+(draft?'':' choose-template')}>
      <aside>
        {draft && <nav aria-label="配置分组">
          {['实验设置','人物管理',...(clock?['活动安排']:[])].map(name=>
            <button key={name} aria-pressed={name===tab} onClick={()=>changeTab(name)}>{name}</button>)}
        </nav>}
        {pond && <img alt="" className="pond" src={pond} />}
        {draft && <div className="roster-meta">
          <div>{draft.agents.length} 位人物　{draft.config.activities?.length??0} 项活动</div>
          {clock && <div>{clock.start_at.replace('T',' ')}　×{clock.time_multiplier}</div>}
        </div>}
      </aside>
      <article className="experiment-card">
      <header className="chapter-heading">
        <h2 className="chapter">{draft?tab:'选择实验模板'}</h2>
        {draft && tab==='实验设置' && <button className="wood" aria-expanded={showTemplates}
          onClick={()=>setShowTemplates(!showTemplates)}>{showTemplates?'收起模板':'切换模板或打开实验'}</button>}
      </header>
      {teacher && <Alert type={exceedsLimit ? 'warning' : 'info'} className="editor-feedback" title={
        '助教模式 · '+(requestCeiling ? '每局模型请求最多 '+requestCeiling+' 次' : '仅限纯规则')+
        (exceedsLimit ? ' · 权限已变更，请调低预算或改用纯规则' : ' · 保存为新实验，原模板不变')
      }/>}
      {readOnly && (
        <Alert
          className="editor-feedback"
          data-testid="readonly-editor-notice"
          type="info"
          showIcon
          title="只读演示入口（可完整浏览实验参数）"
          description="可自由切换清华园预设或打开已保存实验，展开查看所有角色简介、初始记忆、兴趣、目标、关系网、活动安排与模型预算；保存、修改与创建运行操作已禁用。"
        />
      )}
      <div hidden={tab!=='实验设置'|| (!!draft&&!showTemplates)}><div className="experiment-toolbar">
        <Button
          type="primary"
          data-testid="new-tsinghua17-hybrid-experiment"
          onClick={() => void openTemplate('tsinghua17_hybrid')}
          disabled={readLocked || requestCeiling === 0}
        >
          清华园 · 17 人混合
        </Button>
        <Button
          data-testid="new-tsinghua17-experiment"
          onClick={() => void openTemplate('tsinghua17')}
          disabled={readLocked}
        >
          清华园 · 17 人纯规则
        </Button>
        <Dropdown
          disabled={readLocked}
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
          <Button data-testid="more-presets-dropdown" disabled={readLocked}>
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
          disabled={readLocked}
          loading={experiments.isPending}
          onChange={(id) => void openExperiment(id)}
          options={experiments.data?.items.map((experiment) => ({
            value: experiment.experiment_id,
            label: experiment.name,
          }))}
        />
      </div>
      </div>{experiments.isError && <Alert className="editor-feedback" type="error" title="无法读取实验列表" description={experiments.error.message}
        action={<Button onClick={() => void experiments.refetch()}>重新获取</Button>} />}
      {message && <Alert className="editor-feedback" data-testid="experiment-feedback" showIcon type={message.type} title={message.text}
        description={fieldErrors.length > 0 && <ul className="field-error-list">
          {fieldErrors.map((error, index) => <li key={index}>{error.loc.slice(1).join(' / ')} · {error.msg}</li>)}
        </ul>} />}
      {!readOnly && runAttempt && !busy && <Alert className="editor-feedback" type="warning" showIcon title="创建结果尚未确认"
        description="重试会复用本次运行标识。"
        action={<Button data-testid="retry-create-run" onClick={() => void launch()}>重试创建运行</Button>} />}
      {!readOnly && createAttempt && !busy && <Alert className="editor-feedback" type="warning" showIcon title="保存结果尚未确认"
        description="重试会复用原实验标识和配置。" />}
      {draft && agent && <Form layout="vertical" className="experiment-editor" data-testid="experiment-editor"
        onFinish={() => void save()}>
        <Form.Item hidden={tab!=='实验设置'} label="实验名称"  htmlFor="experiment-name" help={fieldError('name')}
          validateStatus={fieldError('name') ? 'error' : undefined}>
          <Input id="experiment-name" data-testid="experiment-name" value={draft.name} readOnly={readOnly} disabled={readLocked}
            onChange={(event) => { if (readOnly) return; const name = event.target.value; setDraft({ ...draft, name }); setDirty(true); }} />
        </Form.Item>
        {draft.config.schema_version === 3 && (
          <Form.Item hidden={tab !== '实验设置'} label="玩家角色" extra={playerFull
            ? '当前地图人数已满，请先在「人物管理」移除一位人物。'
            : '可在「人物管理」修改玩家的姓名、外观和出生地点。'}>
            <Space wrap>
              <Button data-testid="toggle-player" disabled={writeLocked || !accessLoaded || playerFull || (playerIndex >= 0 && draft.agents.length === 1)}
                onClick={togglePlayer}>{playerIndex < 0 ? '加入独立玩家' : '移除玩家'}</Button>
              {playerIndex >= 0 && <Button type="link" onClick={() => { setAgentIndex(playerIndex); changeTab('人物管理'); }}>
                {readOnly ? '查看玩家' : '编辑玩家'} · {draft.agents[playerIndex].name}
              </Button>}
            </Space>
          </Form.Item>
        )}
        {draft.config.schema_version === 3 && tab === '实验设置' && (
          <ObjectSettingsEditor value={draft.config.world_objects} disabled={writeLocked || !accessLoaded}
            onChange={world_objects => {
              if (writeLocked || !accessLoaded || draft.config.schema_version !== 3) return;
              setDraft({ ...draft, config: { ...draft.config, world_objects } });
              setDirty(true);
            }} />
        )}
        {draft.config.schema_version === 3 && (
          <div className="editor-fields">
            {clock && <><section className="clock-fields" hidden={tab!=='实验设置'}>
              <Form.Item label="校园起始时间">
                <Input type="datetime-local" value={clock.start_at} disabled={writeLocked}
                  onChange={event => changeClock({ ...clock, start_at: event.target.value })} />
              </Form.Item>
              <Form.Item label="校园倍率（1–120）">
                <Input type="number" min={1} max={120} disabled={writeLocked} value={clock.time_multiplier}
                  onChange={event => changeClock({ ...clock, time_multiplier: Number(event.target.value) })} />
              </Form.Item>
              </section><section hidden={tab!=='活动安排'}><ActivityEditor config={draft.config} agents={draft.agents.filter(a => a.tier !== 'player')} locked={readLocked} readOnly={readOnly} update={activities => {
                if (readOnly) return;
                setDraft({ ...draft, config: { ...draft.config, activities } });
                setDirty(true);
              }} />
              </section>{tab==='实验设置' && draft.config.simulation_mode === 'hybrid' && draft.config.budget.max_output_tokens_per_call < 2048 &&
                <Alert type="warning" title="输出上限低于 2048 Token，较长规划可能被截断。" />}
            </>}
            <section className="model-fields" hidden={tab!=='实验设置'}>
            <h2 className="chapter">模型与预算</h2>
            <Form.Item label="决策模式"  htmlFor="v3-simulation-mode" help={fieldError('simulation_mode')}>
              <Select
                id="v3-simulation-mode"
                data-testid="v3-simulation-mode"
                value={draft.config.simulation_mode}
                disabled={writeLocked}
                virtual={false}
                options={[
                  { value: 'hybrid', label: '混合模型 · 对话与自主决策', disabled: requestCeiling === 0 },
                  { value: 'rule', label: '纯规则 · 零模型调用' },
                ]}
                onChange={(simulation_mode: 'rule' | 'hybrid') => {
                  if (writeLocked) return;
                  setDraft(changeDecisionSettings(draft, writeLocked, { mode: simulation_mode }));
                  setDirty(true);
                }}
              />
            </Form.Item>
            <Form.Item label="请求上限（次）" htmlFor="v3-budget-max-requests" help={fieldError('budget', 'max_model_requests')}>
              <Input
                id="v3-budget-max-requests"
                data-testid="v3-budget-max-requests"
                type="number"
                min={0}
                max={requestCeiling}
                value={draft.config.budget.max_model_requests}
                disabled={writeLocked}
                onChange={(event) => {
                  if (writeLocked || draft.config.schema_version !== 3) return;
                  const parsed = Math.max(0, Math.min(requestCeiling, Math.floor(Number(event.target.value) || 0)));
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
            {memory && <Form.Item label="多轮认知记忆" htmlFor="cognition-mode"
              help={fieldError('cognition', 'version') || (memory.value === 'on'
                ? '结合过往行动、约定和反思做决定。' : '沿用 Stage 7.1 单轮决策，整场共享请求额度。')}>
              <Select id="cognition-mode" data-testid="cognition-mode" virtual={false} {...memory}
                options={[{ value: 'on', label: '开启 · 多轮认知' }, { value: 'off', label: '关闭 · 单轮对照' }]}
                onChange={(value: 'on' | 'off') => {
                  if (writeLocked) return;
                  setDraft(changeDecisionSettings(draft, writeLocked, { enabled: value === 'on' }));
                  setDirty(true);
                }} />
            </Form.Item>}
            {memory && draft.config.cognition && <Form.Item label="预算覆盖校园日数" htmlFor="cognitive-days"
              help={fieldError('cognition', 'budget_days') || '从开局起每 24 校园小时分配额度，余量结转。不会自动结束运行。'}>
              <Input id="cognitive-days" type="number" min={1} max={100000} disabled={writeLocked}
                value={draft.config.cognition.budget_days}
                onChange={event => {
                  if (writeLocked) return;
                  setDraft(changeDecisionSettings(draft, writeLocked, { days: event.target.valueAsNumber }));
                  setDirty(true);
                }} />
            </Form.Item>}
            {hybrid && <Form.Item label="每次输出（Token）" htmlFor="v3-output"
              help={fieldError('budget','max_output_tokens_per_call')}>
              <Input id="v3-output" type="number" min={1} disabled={writeLocked}
                value={draft.config.budget.max_output_tokens_per_call}
                onChange={event=>{
                  if(writeLocked || draft.config.schema_version!==3)return;
                  const max_output_tokens_per_call=Math.max(1,Math.floor(Number(event.target.value)));
                  setDraft({...draft,config:{...draft.config,budget:{...draft.config.budget,max_output_tokens_per_call}}});
                  setDirty(true);
                }}/>
            </Form.Item>}
            {hybrid&&!teacher&&<ModelSettings model={model} personal={personal} toggle={toggle} onPending={changeKey}/>}
            </section>
          </div>
        )}
        <section hidden={tab!=='人物管理'}>
        {maxAgents !== null && (
          <div className="activity-row roster-toolbar">
            <div className="roster-toolbar-title">
              <strong>校园人物 · {draft.agents.length}/{maxAgents}</strong>
              <small>核心 {draft.agents.filter(a => (a.tier ?? 'core') === 'core').length} · 背景 {draft.agents.filter((a) => a.tier === 'background').length}{playerIndex >= 0 && ' · 玩家 1'}</small>
            </div>
            <Space size={8} wrap>
              <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
                <Button
                  type="primary"
                  className="activity-add-btn"
                  data-testid="agent-add"
                  disabled={writeLocked || draft.agents.length >= maxAgents}
                  onClick={addAgent}
                >
                  ＋ 添加人物
                </Button>
              </Tooltip>
              <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
                <Button
                  danger
                  data-testid="agent-remove"
                  title={lastHost ? '请先添加其他 AI 人物或调整主持型活动' : undefined}
                  disabled={writeLocked || draft.agents.length <= 1 || lastHost}
                  onClick={removeCurrentAgent}
                >
                  移除当前
                </Button>
              </Tooltip>
            </Space>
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
              disabled={readLocked}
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
                <i className="roster-face" style={spritePortraitStyle(resolveSpriteSheetSpec(item.sprite_key))}/>{item.name}
                {item.tier === 'player' ? ' · 玩家' : isV3 && item.tier === 'core' ? ' ★' : ''}
              </span>
            ),
          }))} />
        <div className="editor-fields">
          {isV3 && (
            <Form.Item label="姓名" htmlFor="agent-name" help={agentError('name')}
              validateStatus={agentError('name') ? 'error' : undefined}>
              <Input id="agent-name" data-testid="agent-name" value={agent.name} maxLength={200} readOnly={readOnly} disabled={readLocked}
                onChange={(event) => updateAgent({ name: event.target.value })} />
            </Form.Item>
          )}
          <Form.Item label="简介" htmlFor="agent-biography" help={agentError('biography')}>
            <Input.TextArea id="agent-biography" value={agent.biography} readOnly={readOnly} disabled={readLocked} autoSize={{ minRows: 2 }}
              onChange={(event) => updateAgent({ biography: event.target.value })} />
          </Form.Item>
          <Form.Item label="初始地点" htmlFor="agent-initial-location" help={agentError('initial_location_id')}>
            <Select id="agent-initial-location" value={agent.initial_location_id} options={locationOptions} disabled={writeLocked} virtual={false}
              onChange={(initial_location_id) => updateAgent({ initial_location_id })} />
          </Form.Item>
          {isV3 && (
            <>
              <Form.Item label="角色像素外观" htmlFor="agent-sprite-key" help={agentError('sprite_key')}>
                <Select
                  id="agent-sprite-key"
                  value={agent.sprite_key ?? 'default'}
                  options={AVAILABLE_SPRITE_OPTIONS}
                  disabled={writeLocked}
                  virtual={false}
                  onChange={(sprite_key) => updateAgent({ sprite_key })}
                />
              </Form.Item>
              <Form.Item label="角色层级" htmlFor="agent-tier" help={agentError('tier')}>
                {agent.tier === 'player' ? <Input id="agent-tier" readOnly value="玩家（手动控制）" /> : <Select
                  id="agent-tier"
                  data-testid="agent-tier"
                  value={agent.tier ?? 'core'}
                  disabled={writeLocked}
                  virtual={false}
                  options={[
                    { value: 'core', label: '核心角色（core · 全程模型感知与自主行动）' },
                    { value: 'background', label: '背景角色（background · 日常规则，被搭话/定向通知升级模型）' },
                  ]}
                  onChange={(tier: 'core' | 'background') => updateAgent({ tier })}
                />}
              </Form.Item>
              <Form.Item label="初始记忆（每行一条，开局注入信息差线索）" htmlFor="agent-initial-memories" help={agentError('initial_memories')}>
                <Input.TextArea
                  id="agent-initial-memories"
                  data-testid="agent-initial-memories"
                  value={agent.initial_memories}
                  readOnly={readOnly}
                  disabled={readLocked}
                  autoSize={{ minRows: 2 }}
                  onChange={(event) => updateAgent({ initial_memories: event.target.value })}
                />
              </Form.Item>
            </>
          )}
          <Form.Item label="兴趣（每行一项）" htmlFor="agent-interests" help={agentError('interests')}>
            <Input.TextArea id="agent-interests" value={agent.interests} readOnly={readOnly} disabled={readLocked} autoSize={{ minRows: 2 }}
              onChange={(event) => updateAgent({ interests: event.target.value })} />
          </Form.Item>
          <Form.Item label="目标（每行一项）" htmlFor="agent-goals" help={agentError('goals')}>
            <Input.TextArea id="agent-goals" value={agent.goals} readOnly={readOnly} disabled={readLocked} autoSize={{ minRows: 2 }}
              onChange={(event) => updateAgent({ goals: event.target.value })} />
          </Form.Item>
        </div>
        {isV3 && (() => {
          const peers = draft.agents.filter((_, idx) => idx !== agentIndex);
          const peerIds = new Set(peers.map((p) => p.agent_id));
          const usedTargets = new Set(agent.relationships.map((row) => row.target));
          const hasAvailablePeer = peers.some((p) => !usedTargets.has(p.agent_id));
          const relSectionError = agentError('relationships');
          return (
            <div className="relationship-section" data-testid="agent-relationships-section">
              <div className="activity-row relationship-toolbar">
                <div className="roster-toolbar-title">
                  <strong>人际关系 · {agent.relationships.length}/{MAX_RELATIONSHIPS_PER_AGENT}</strong>
                  <small>
                    {draft.config.schema_version === 3 && draft.config.simulation_mode === 'rule'
                      ? '纯规则模式暂不生效，切换为混合模型后将注入角色提示词'
                      : '单向视角，可一键同步给对方'}
                  </small>
                </div>
                <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
                  <Button
                    type="primary"
                    className="activity-add-btn"
                    data-testid="relationship-add"
                    disabled={writeLocked || agent.relationships.length >= MAX_RELATIONSHIPS_PER_AGENT || !hasAvailablePeer}
                    onClick={addRelationship}
                  >
                    ＋ 添加关系
                  </Button>
                </Tooltip>
              </div>
              {relSectionError && <Alert className="editor-feedback" type="error" showIcon title={relSectionError} />}
              {!agent.relationships.length && (
                <Typography.Paragraph type="secondary">
                  {peers.length ? '该角色暂未设定人际关系。' : '当前只有 1 位角色，添加更多人物后可建立关系。'}
                </Typography.Paragraph>
              )}
              {agent.relationships.map((row, index) => {
                const isKnownPeer = peerIds.has(row.target);
                const rowError = agentError('relationships', row.target);
                const otherUsed = new Set(agent.relationships.filter((_, i) => i !== index).map((r) => r.target));
                const options = [
                  ...peers.map((peer) => ({
                    value: peer.agent_id,
                    label: `${peer.name}（${peer.tier === 'background' ? '背景' : '核心'}）`,
                    disabled: otherUsed.has(peer.agent_id),
                  })),
                  ...(!isKnownPeer && row.target
                    ? [{ value: row.target, label: `${row.target}（外部/历史名称）`, disabled: false }]
                    : []),
                ];
                return (
                  <div className="relationship-row" key={row.key} data-testid={`relationship-row-${index}`}>
                    <Form.Item label="关系对象" htmlFor={`relationship-target-${index}`}>
                      <Select
                        id={`relationship-target-${index}`}
                        data-testid={`relationship-target-${index}`}
                        showSearch
                        optionFilterProp="label"
                        value={row.target}
                        options={options}
                        disabled={writeLocked}
                        virtual={false}
                        onChange={(target: string) => updateAgent({
                          relationships: agent.relationships.map((item, i) => (i === index ? { ...item, target } : item)),
                        })}
                      />
                    </Form.Item>
                    <Form.Item
                      label="关系描述"
                      htmlFor={`relationship-desc-${index}`}
                      help={rowError || (!row.description.trim() ? '填写描述后保存生效（≤200字）' : undefined)}
                      validateStatus={rowError ? 'error' : undefined}
                    >
                      <Input
                        id={`relationship-desc-${index}`}
                        data-testid={`relationship-desc-${index}`}
                        value={row.description}
                        maxLength={MAX_RELATIONSHIP_TEXT_CHARS}
                        placeholder="如：301 室友、博士导师、摄影搭档"
                        readOnly={readOnly}
                        disabled={readLocked}
                        onChange={(event) => updateAgent({
                          relationships: agent.relationships.map((item, i) =>
                            (i === index ? { ...item, description: event.target.value } : item)),
                        })}
                      />
                    </Form.Item>
                    <div className="relationship-actions">
                      <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
                        <Button
                          data-testid={`relationship-sync-${index}`}
                          disabled={writeLocked || !isKnownPeer || !row.description.trim()}
                          onClick={() => syncRelationship(row.target, row.description)}
                        >
                          同步给对方
                        </Button>
                      </Tooltip>
                      <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
                        <Button
                          danger
                          aria-label={`删除关系 ${index + 1}`}
                          data-testid={`relationship-remove-${index}`}
                          disabled={writeLocked}
                          onClick={() => updateAgent({
                            relationships: agent.relationships.filter((_, i) => i !== index),
                          })}
                        >
                          删除
                        </Button>
                      </Tooltip>
                    </div>
                  </div>
                );
              })}
            </div>
          );
        })()}
        <Typography.Title level={5}>角色日程</Typography.Title>
        {!agent.schedule.length && <Typography.Paragraph type="secondary">该角色没有日程。</Typography.Paragraph>}
        {agent.schedule.map((item, index) => (
          <div className="schedule-row" key={item.schedule_id ?? `new-${index}`}>
            <Form.Item label={clock ? '校园出发时间' : '出发时间（仿真毫秒）'} htmlFor={`schedule-time-${index}`}
              help={agentError('schedule', index, 'at_sim_time_ms')} validateStatus={agentError('schedule', index, 'at_sim_time_ms') ? 'error' : undefined}>
              <Input id={`schedule-time-${index}`} data-testid={`schedule-time-${index}`} type={clock ? 'datetime-local' : 'number'}
                min={clock?.start_at} value={clock && item.at_sim_time_ms != null ? campusTime(clock, item.at_sim_time_ms) : item.at_sim_time_ms ?? ''} disabled={writeLocked}
                onChange={(event) => {
                  const value = event.target.value;
                  updateAgent({ schedule: agent.schedule.map((row, i) => i === index ? { ...row, at_sim_time_ms: value === '' ? null : clock ? simulationTime(clock, value) : Number(value) } : row) });
                }} />
            </Form.Item>
            <Form.Item label="目的地" htmlFor={`schedule-target-${index}`}
              help={agentError('schedule', index, 'target_location_id')} validateStatus={agentError('schedule', index, 'target_location_id') ? 'error' : undefined}>
              <Select id={`schedule-target-${index}`} value={item.target_location_id} options={locationOptions} disabled={writeLocked} virtual={false}
                onChange={(target_location_id) => updateAgent({ schedule: agent.schedule.map((row, i) => i === index ? { ...row, target_location_id } : row) })} />
            </Form.Item>
            <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
              <Button className="schedule-remove" aria-label={`删除日程 ${index + 1}`} disabled={writeLocked}
                onClick={() => updateAgent({ schedule: agent.schedule.filter((_, i) => i !== index) })}>删除</Button>
            </Tooltip>
          </div>
        ))}
        <Space wrap>
          <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
            <Button data-testid="schedule-add" disabled={writeLocked || agent.tier === 'player'} onClick={() => updateAgent({ schedule: [
              ...agent.schedule, { schedule_id: null, at_sim_time_ms: 0, target_location_id: agent.initial_location_id },
            ] })}>添加日程</Button>
          </Tooltip>
        </Space></section>
        <details className="config-summary"><summary>创建摘要</summary><h2>{draft.name}</h2>
          <p>{draft.agents.length} 位人物　{draft.config.locations.length} 处地点　{draft.config.activities?.length??0} 项活动</p>
          {clock&&<p>{clock.start_at.replace('T',' ')}　校园时间 ×{clock.time_multiplier}</p>}
          <p>{draft.config.schema_version===3&&draft.config.simulation_mode==='hybrid'?'混合决策 · 请求上限 '+draft.config.budget.max_model_requests:'纯规则 · 零模型调用'}</p>
          {hybrid&&<p>模型来源　{personal?(model.session?.preset??'待重新配置')+' · 个人额度':'服务器配置'}</p>}
        <p>{readOnly ? '只读演示入口仅供参数查看。' : '进入校园后等待你开始仿真。'}</p></details>
        <footer className="config-actions"><span>{readOnly ? '只读浏览 · 不可保存或运行' : (dirty?'尚未保存':'已保存')}</span>
          <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
            <Button data-testid="save-experiment" type="text" htmlType="submit" loading={busy === 'save'} disabled={readOnly || exceedsLimit || Boolean(runAttempt || busy)}>
              {createAttempt ? '重试保存原请求' : '保存实验'}
            </Button>
          </Tooltip>
          <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
            <Button data-testid="create-run" loading={busy === 'run'} type="primary" disabled={writeLocked || exceedsLimit}
              onClick={() => void launch()}>创建并进入校园</Button>
          </Tooltip>
        </footer>
      </Form>}
    </article></div>
  );
}
