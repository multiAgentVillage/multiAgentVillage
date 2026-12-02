import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Col, Empty, Row, Space, Spin, Tag, Typography } from 'antd';
import { getAgent, getRunState } from '../../api/simulation';
import type { AgentSummary, DomainEvent, RunState, RunStatus } from '../../api/simulation';
import { useUiStore } from '../../stores/ui-store';
import { NoticeComposer } from './NoticeComposer';
import { CampusMap } from './CampusMap';
import { RunControls } from './RunControls';
import { useEventFeed, useRunUpdates } from './useEventFeed';
import type { ConnectionState } from './useEventFeed';

const statusNames: Record<RunStatus, string> = {
  DRAFT: '草稿', READY: '就绪', RUNNING: '运行中', PAUSED: '已暂停', FINISHED: '已结束', FAILED: '运行失败',
};
const connectionNames: Record<ConnectionState, string> = {
  connecting: '正在同步运行状态', connected: '实时连接正常', reconnecting: '正在重连', offline: '网络离线 · 等待恢复',
};

const decisionNames = { idle: '空闲', pending: '等待评估', running: '评估中', failed: '评估失败' };
const priorityNames: Record<'high' | 'normal' | 'low', string> = { high: '高', normal: '中', low: '低' };
const priorityColors: Record<'high' | 'normal' | 'low', string | undefined> = { high: 'volcano', normal: 'blue', low: undefined };

function locationLabel(run: RunState, locationId: string | null | undefined) {
  return run.locations.find((location) => location.location_id === locationId)?.name ?? '—';
}

function agentNameById(run: RunState, agentId: unknown) {
  if (typeof agentId !== 'string') return undefined;
  return run.agents.find((item) => item.agent_id === agentId)?.name ?? agentId;
}

function agentLocation(run: RunState, agent: AgentSummary) {
  if (agent.action) return `前往${locationLabel(run, agent.action.to_location_id)}`;
  if (agent.chatting_with) return `与${agentNameById(run, agent.chatting_with)}交谈`;
  if (agent.activity_description) return agent.activity_description;
  if (!agent.location_id && run.status === 'FINISHED' && agent.position) return '途中停止';
  return agent.location_name ?? '位置未知';
}

export function simTime(ms: number) {
  const seconds = Math.floor(ms / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}

function eventHeading(type: string) {
  if (type === 'NoticePublished') return '活动通知已发布';
  if (type === 'MessageDelivered') return '角色对话';
  if (type === 'ActionCompleted') return '行动已完成';
  if (type === 'AgentObserved') return '周边视野观察';
  return type;
}

function eventDescription(event: DomainEvent, run: RunState) {
  const { payload } = event;
  if (event.type === 'NoticePublished') return typeof payload.content === 'string' ? payload.content : undefined;
  if (event.type === 'MessageDelivered') {
    const from = agentNameById(run, payload.from_agent_id) ?? '角色';
    const to = agentNameById(run, payload.to_agent_id) ?? '同伴';
    const text = typeof payload.message === 'string' ? payload.message : '';
    return `${from} 对 ${to} 说：「${text}」`;
  }
  const agent = agentNameById(run, payload.agent_id);
  const location = (key: string) => typeof payload[key] === 'string' ? locationLabel(run, payload[key]) : '—';
  if (event.type === 'ActionStarted') {
    const actionType = typeof payload.type === 'string' ? payload.type : 'MOVE';
    if (actionType === 'TALK') {
      const target = agentNameById(run, payload.target_agent_id) ?? '同伴';
      return `${agent ?? '角色'}正在与${target}交谈。`;
    }
    if (actionType === 'WAIT' || actionType === 'JOIN_ACTIVITY') {
      const desc = typeof payload.description === 'string' && payload.description
        ? payload.description
        : (actionType === 'JOIN_ACTIVITY' ? '参与校园活动' : '停留活动');
      const emoji = typeof payload.emoji === 'string' && payload.emoji ? `${payload.emoji} ` : '';
      return `${agent ?? '角色'}开始${emoji}${desc}。`;
    }
    return payload.replaces_action_id
      ? `${agent ?? '角色'}从途中改道前往${location('to_location_id')}。`
      : `${agent ?? '角色'}从${location('from_location_id')}前往${location('to_location_id')}。`;
  }
  if (event.type === 'ActionCompleted') {
    const actionType = typeof payload.type === 'string' ? payload.type : '行动';
    return `${agent ?? '角色'}结束了 ${actionType}（位于${location('location_id')}）。`;
  }
  if (event.type === 'AgentArrived') return `${agent ?? '角色'}抵达${location('location_id')}。`;
  if (event.type === 'AgentObserved') {
    const seen = Array.isArray(payload.observed_agent_ids) ? payload.observed_agent_ids.length : 0;
    return `${agent ?? '角色'}观察到周边 ${seen} 名角色。`;
  }
  if (event.type === 'DecisionRecorded') return `${agent ?? '角色'} · ${typeof payload.summary === 'string' ? payload.summary : payload.action}`;
  if (event.type === 'ActionInterrupted') {
    if (payload.reason === 'schedule_changed') return `${agent ?? '角色'}的新日程已到，结束原路线。`;
    if (payload.reason === 'conversation_started') return `${agent ?? '角色'}被搭话，暂停当前停留活动。`;
    if (payload.reason === 'conversation_partner_left') return `${agent ?? '角色'}因对方离开，结束了刚才的对话。`;
    if (payload.reason === 'conversation_timeout') return `${agent ?? '角色'}等待回复超时，对话已自动结束。`;
    return `${agent ?? '角色'}停在当前位置。`;
  }
  if (event.type === 'ActionRejected') return `${agent ?? '角色'}的行动提案被拒绝 · ${payload.reason}`;
  if (payload.reason === 'restart_recovery') return '服务重启后等待继续。';
  return undefined;
}

function EventTimeline({ events, run }: { events: DomainEvent[]; run: RunState }) {
  if (!events.length) return <Empty description="还没有事件。" image={Empty.PRESENTED_IMAGE_SIMPLE} />;
  return (
    <ol className="event-timeline" data-testid="event-timeline">
      {[...events].reverse().map((event) => (
        <li key={event.event_id} data-testid={`event-${event.event_id}`} data-command-id={event.causation_id}
          data-event-type={event.type} data-seq={event.seq} data-sim-time-ms={event.sim_time_ms}>
          <div className="event-marker" />
          <div className="event-body">
            <div className="event-heading">
              <strong>{eventHeading(event.type)}</strong>
              <span>#{event.seq} · {simTime(event.sim_time_ms)}</span>
            </div>
            {eventDescription(event, run) && <p className="notice-text">{eventDescription(event, run)}</p>}
            <Typography.Text type="secondary" className="event-cause">来源 {event.causation_id}</Typography.Text>
          </div>
        </li>
      ))}
    </ol>
  );
}

export function Workbench({ runId }: { runId: string }) {
  const connection = useRunUpdates(runId);
  const connected = connection === 'connected';
  const state = useQuery({
    queryKey: ['run', runId], queryFn: ({ signal }) => getRunState(runId, signal),
    refetchInterval: connected ? 500 : false, refetchOnWindowFocus: connected, refetchOnReconnect: false,
    staleTime: 0,
  });
  const events = useEventFeed(runId, connected);
  const selectedAgentId = useUiStore((value) => value.selectedAgentId);
  const selectAgent = useUiStore((value) => value.selectAgent);
  const mapExpanded = useUiStore((value) => value.mapExpanded);
  const selected = state.data?.agents.find((agent) => agent.agent_id === selectedAgentId)
    ?? state.data?.agents.find((agent) => agent.name === '陈宇') ?? state.data?.agents[0];
  const memories = useQuery({
    queryKey: ['agent', runId, selected?.agent_id],
    queryFn: ({ signal }) => getAgent(runId, selected!.agent_id, signal),
    enabled: Boolean(selected && connected), refetchInterval: 2_000, refetchOnWindowFocus: true,
  });

  if (state.isPending) return <Card><Spin description="正在读取当前运行…" /></Card>;
  if (!state.data) return (
    <Alert type="error" showIcon title="无法读取运行" description={state.error?.message}
      action={<Button onClick={() => void state.refetch()}>重新获取</Button>} />
  );
  const run = state.data;
  const active = connected && !state.isError;
  const eventItems = events.data?.items ?? [];
  const selectedGoal = selected?.current_goal;

  return (
    <Space orientation="vertical" size={24} style={{ width: '100%' }}>
      <Card className="run-overview" styles={{ body: { paddingBlock: 20 } }}>
        <div className="overview-top">
          <div>
            <Typography.Text className="eyebrow">当前运行</Typography.Text>
            <h2>{run.name}</h2>
            <Typography.Text type="secondary" className="trace-id" data-testid="current-run-id">{run.run_id}</Typography.Text>
          </div>
          <div className="connection-state" role="status" data-testid="stream-status" data-connection={connection}>
            <span className={`connection-dot ${connection === 'connected' ? 'is-connected' : ''}`} />
            {connectionNames[connection]}
          </div>
        </div>
        <div className="run-stats">
          <div><span>运行状态</span><strong data-testid="run-status" data-status={run.status}>{statusNames[run.status]}</strong></div>
          <div><span>仿真时间</span><strong data-testid="sim-time" data-sim-time-ms={run.sim_time_ms}>{simTime(run.sim_time_ms)}</strong></div>
          <div><span>参与角色</span><strong>{run.agents.length}<small>名</small></strong></div>
          <div><span>已同步事件</span><strong data-testid="event-cursor">{events.data?.lastSeq ?? 0}<small>条</small></strong></div>
          {run.budget && (
            <div>
              <span>{run.simulation_mode === 'hybrid' ? '模型预算（混合）' : '模型预算（规则）'}</span>
              <strong data-testid="run-budget">
                {run.budget.used}<small>/{run.budget.max}</small>
              </strong>
            </div>
          )}
        </div>
        {run.recovery_reason && <Alert className="editor-feedback" type="info" showIcon title="服务重启后，运行已暂停。继续前会校验配置。" />}
        {run.rule_status?.status === 'degraded' && <Alert className="editor-feedback" type="warning" showIcon
          title={`规则评估有 ${run.rule_status.failed_jobs} 个失败任务`} description={run.rule_status.message} />}
        <RunControls runId={runId} status={run.status} events={eventItems} connected={active} />
      </Card>
      {state.isError && <Alert type="warning" showIcon title="运行状态暂时无法刷新，当前展示上次读取的结果。" description={state.error.message} />}
      <Row gutter={[24, 24]}>
        <Col xs={24} lg={mapExpanded ? 24 : 15}>
          <Space orientation="vertical" size={24} style={{ width: '100%' }}>
            <CampusMap run={run} events={eventItems} connected={active} selected={selected?.agent_id} onSelect={selectAgent} />
            {!mapExpanded && (
              <>
                <NoticeComposer runId={runId} status={run.status} events={eventItems} connected={active} />
                <Card title="事件时间线" extra={<Button size="small" disabled={!connected} loading={events.isFetching}
                  onClick={() => void events.refetch()}>补拉事件</Button>}>
                  <Typography.Paragraph type="secondary" className="section-intro">展示已生效的事实。断线后按事件序号补齐，最新事件在上方。</Typography.Paragraph>
                  {events.isError && <Alert type="warning" showIcon title="事件同步暂时失败，将自动重试。" description={events.error.message} />}
                  {events.isPending && connected ? <Spin description="正在补拉事件…" /> : <EventTimeline events={eventItems} run={run} />}
                </Card>
              </>
            )}
          </Space>
        </Col>
        <Col xs={24} lg={mapExpanded ? 24 : 9}>
          <Space orientation="vertical" size={24} style={{ width: '100%' }}>
            <Card title="校园角色" extra={<Typography.Text type="secondary">{run.agents.length}名</Typography.Text>}>
              <div className="agent-grid" data-testid="agent-list">
                {run.agents.map((agent) => (
                  <button type="button" key={agent.agent_id} aria-pressed={agent.agent_id === selected?.agent_id}
                    aria-label={`查看${agent.name}的记忆`} onClick={() => selectAgent(agent.agent_id)}
                    className={`agent-button ${agent.agent_id === selected?.agent_id ? 'is-selected' : ''}`}>
                    <span className="agent-avatar">{agent.emoji ?? agent.name.slice(0, 1)}</span>
                    <span><strong>{agent.name}</strong><small>{agentLocation(run, agent)}</small></span>
                  </button>
                ))}
              </div>
              <div className="location-list" aria-label="校园地点">
                {run.locations.map((location) => <Tag key={location.location_id} color={location.is_open ? undefined : 'red'}>
                  {location.name}
                  {location.notes && location.notes.length > 0 ? ` · 便签${location.notes.length}` : ''}
                  {location.is_open ? '' : ' · 关闭'}
                </Tag>)}
              </div>
            </Card>
            {selected && <Card title={`${selected.name}的状态`} className="agent-detail" data-testid="agent-detail"
              data-agent-id={selected.agent_id} data-location-id={selected.location_id ?? ''} data-action-id={selected.action?.action_id ?? ''}>
              <dl>
                <div><dt>位置</dt><dd>{agentLocation(run, selected)}</dd></div>
                {selected.arena_id && <div><dt>所在区域</dt><dd>{selected.arena_id}</dd></div>}
                <div><dt>当前目标</dt><dd>{locationLabel(run, selectedGoal)}</dd></div>
                {selected.activity_description && <div><dt>当前活动</dt><dd>{selected.emoji ? `${selected.emoji} ` : ''}{selected.activity_description}</dd></div>}
                {selected.chatting_with && <div><dt>对话对象</dt><dd>{agentNameById(run, selected.chatting_with)}</dd></div>}
                <div><dt>规则评估</dt><dd>{selected.decision_status ? decisionNames[selected.decision_status.status] : '—'}</dd></div>
                {selected.decision_status?.error_code && <div><dt>失败原因</dt><dd>{selected.decision_status.error_code}</dd></div>}
                <div><dt>上一次生效的决策</dt><dd>{selected.last_decision?.summary ?? '—'}</dd></div>
                {selected.last_decision?.message && <div><dt>最近发言</dt><dd>{selected.last_decision.message}</dd></div>}
              </dl>
            </Card>}
            {mapExpanded && (
              <>
                <NoticeComposer runId={runId} status={run.status} events={eventItems} connected={active} />
                <Card title="事件时间线" extra={<Button size="small" disabled={!connected} loading={events.isFetching}
                  onClick={() => void events.refetch()}>补拉事件</Button>}>
                  <Typography.Paragraph type="secondary" className="section-intro">展示已生效的事实。断线后按事件序号补齐，最新事件在上方。</Typography.Paragraph>
                  {events.isError && <Alert type="warning" showIcon title="事件同步暂时失败，将自动重试。" description={events.error.message} />}
                  {events.isPending && connected ? <Spin description="正在补拉事件…" /> : <EventTimeline events={eventItems} run={run} />}
                </Card>
              </>
            )}
            {run.activities && run.activities.length > 0 && <Card title="校园活动">
              {run.activities.map((item) => <div className="activity-row" key={item.activity_id}>
                <strong>{item.name}</strong><span>{locationLabel(run, item.location_id)} · {simTime(item.starts_at_ms)}–{simTime(item.ends_at_ms)}</span>
              </div>)}
            </Card>}
            {selected && <Card title={`${selected.name}的后续日程`} extra={<Tag>{memories.data?.schedule?.length ?? 0}条</Tag>}>
              {memories.isPending ? <Spin description="正在读取日程…" />
                : !memories.data?.schedule?.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办后续日程。" />
                  : <ul className="memory-list" data-testid="agent-schedule-list">
                    {memories.data.schedule.map((item) => <li key={item.schedule_id}>
                      <p>
                        <strong>{simTime(item.at_sim_time_ms)}</strong>
                        {' · '}
                        {item.target_location_name ?? locationLabel(run, item.target_location_id)}
                        {' '}
                        <Tag color={priorityColors[item.priority]}>优先级：{priorityNames[item.priority]}</Tag>
                      </p>
                      {item.description && <span>{item.description}</span>}
                    </li>)}
                  </ul>}
            </Card>}
            <Card title={selected ? `${selected.name}的观察记忆` : '观察记忆'} extra={<Tag>{memories.data?.memories.length ?? 0}条</Tag>}>
              <Typography.Paragraph type="secondary" className="section-intro">选择角色，查看其从通知中获得的信息。</Typography.Paragraph>
              {memories.isError && <Alert type="warning" showIcon title="记忆暂时无法刷新，将自动重试。" description={memories.error.message} />}
              {memories.isPending && selected ? <Spin description="正在读取记忆…" />
                : !memories.data?.memories.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂时没有观察记忆。通知生效后请稍候。" />
                  : <ul className="memory-list" data-testid="memory-list">
                    {memories.data.memories.map((memory) => <li key={memory.memory_id}>
                      <p>{memory.content}</p>
                      <span>
                        {simTime(memory.sim_time_ms)}
                        {typeof memory.importance === 'number' && memory.importance > 0 ? ` · 重要度 ${memory.importance}/10` : ''}
                        {' · 来源事件'}
                      </span>
                      <Typography.Text className="trace-id">{memory.source_event_id}</Typography.Text>
                    </li>)}
                  </ul>}
            </Card>
          </Space>
        </Col>
      </Row>
    </Space>
  );
}
