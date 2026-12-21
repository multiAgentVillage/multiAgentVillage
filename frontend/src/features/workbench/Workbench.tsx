import { ActivityDetails } from './ActivityDetails';
import type { PublicSpeech } from '../../api/simulation';
import { campusStamp, campusTime } from './campus-time';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Col, Empty, Input, Row, Segmented, Select, Space, Spin, Switch, Tag, Tooltip, Typography } from 'antd';
import { useMemo, useState } from 'react';
import { getAgent, getRunMetrics, getRunState } from '../../api/simulation';
import type { AgentSummary, DomainEvent, RunMetrics, RunState, RunStatus } from '../../api/simulation';
import { useUiStore } from '../../stores/ui-store';
import type { WorkbenchMode } from '../../stores/ui-store';
import { CampusMap } from './CampusMap';
import { confirmationEventsFromFeed } from './event-state';
import { resolveSpriteSheetSpec, spritePortraitStyle } from './map/asset-registry';
import { NoticeComposer } from './NoticeComposer';
import { ReplayPlayerBar } from './replay/ReplayPlayerBar';
import { useReplayController } from './replay/useReplayController';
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

type AgentStatusFilter = 'all' | 'talking' | 'moving' | 'activity' | 'idle';
type AgentTierFilter = 'all' | 'core' | 'background';
type TimelineFilter = 'public' | 'speech' | 'all' | 'dialogue' | 'notice' | 'movement' | 'rejected';

const TIMELINE_PAGE_SIZE = 100;

function locationLabel(run: RunState, locationId: string | null | undefined) {
  return run.locations.find((location) => location.location_id === locationId)?.name ?? '—';
}

function agentNameById(run: RunState, agentId: unknown) {
  if (typeof agentId !== 'string') return undefined;
  return run.agents.find((item) => item.agent_id === agentId)?.name ?? agentId;
}

function agentStatusKind(agent: AgentSummary): Exclude<AgentStatusFilter, 'all'> {
  if (agent.chatting_with) return 'talking';
  if (agent.action) return 'moving';
  if (agent.activity_description) return 'activity';
  return 'idle';
}

function agentLocation(run: RunState, agent: AgentSummary) {
  if (agent.action) return `前往${locationLabel(run, agent.action.to_location_id)}`;
  if (agent.chatting_with) return `与${agentNameById(run, agent.chatting_with)}交谈`;
  if (agent.is_sleeping) return '睡眠中';
  if (agent.activity_id) return (agent.activity_role === 'host' ? '主持 · ' : '参加 · ')
    + (run.activities?.find(a => a.activity_id === agent.activity_id)?.name ?? agent.activity_id);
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
  const speech = payload.public_speech as PublicSpeech | undefined;
  if (speech) return `${agentNameById(run, speech.speaker_agent_id)} 公开发言 · ${speech.message}`;
  if (event.type === 'NoticePublished') {
    const text = typeof payload.content === 'string' ? payload.content : '';
    const recipients = Array.isArray(payload.recipient_agent_ids) ? payload.recipient_agent_ids : [];
    const isBroadcast = payload.is_broadcast === true
      || (payload.is_broadcast === undefined && recipients.length >= run.agents.length && run.agents.length > 1);
    const prefix = isBroadcast ? '[全体广播] ' : `[定向 ${recipients.length} 人] `;
    return text ? `${prefix}${text}` : undefined;
  }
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
    if (payload.reason === 'host_left') return `${agent ?? '角色'}因主持人离场结束参与。`;
    if (payload.reason === 'conversation_failed') return `${agent ?? '角色'}未能继续回复，对话已结束。`;
    if (payload.reason === 'conversation_timeout') return `${agent ?? '角色'}等待回复超时，对话已自动结束。`;
    return `${agent ?? '角色'}停在当前位置。`;
  }
  if (event.type === 'ActionRejected') return `${agent ?? '角色'}的行动提案被拒绝 · ${payload.reason}`;
  if (payload.reason === 'restart_recovery') return '服务重启后等待继续。';
  return undefined;
}

function matchesTimelineFilter(event: DomainEvent, filter: TimelineFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'speech') return !!event.payload.public_speech;
  if (filter === 'public') return !!event.payload.activity_id || !!(event.payload.experience as {activity_id?: string})?.activity_id;
  if (filter === 'dialogue') return event.type === 'MessageDelivered';
  if (filter === 'notice') return event.type === 'NoticePublished';
  if (filter === 'movement') {
    return event.type === 'ActionStarted'
      || event.type === 'AgentArrived'
      || event.type === 'ActionCompleted'
      || event.type === 'ActionInterrupted';
  }
  return event.type === 'ActionRejected';
}

function eventInvolvesAgent(event: DomainEvent, agentId: string): boolean {
  const speech = event.payload.public_speech as PublicSpeech | undefined;
  if (speech?.recipient_agent_ids.includes(agentId)) return true;
  if (Array.isArray(event.payload.perceived_agent_ids) && event.payload.perceived_agent_ids.includes(agentId)) return true;
  const { payload } = event;
  if (payload.agent_id === agentId || payload.from_agent_id === agentId || payload.to_agent_id === agentId || payload.partner_agent_id === agentId) {
    return true;
  }
  if (event.type === 'NoticePublished' && Array.isArray(payload.recipient_agent_ids)) {
    return payload.recipient_agent_ids.includes(agentId);
  }
  return false;
}

function EventTimeline({
  events,
  allEvents,
  run,
  selectedAgentId,
  selectedAgentName,
  totalSeq,
  onSelectEvent,
  activeSeq,
}: {
  events: DomainEvent[];
  allEvents?: DomainEvent[];
  run: RunState;
  selectedAgentId?: string;
  selectedAgentName?: string;
  totalSeq: number;
  onSelectEvent?: (event: DomainEvent) => void;
  activeSeq?: number;
}) {
  const [filter, setFilter] = useState<TimelineFilter>('all');
  const [onlySelected, setOnlySelected] = useState(false);
  const [showFutureEvents, setShowFutureEvents] = useState(false);
  const [visibleLimit, setVisibleLimit] = useState(TIMELINE_PAGE_SIZE);
  const sourceEvents = showFutureEvents && allEvents ? allEvents : events;

  const filtered = useMemo(() => {
    const out: DomainEvent[] = [];
    for (let i = sourceEvents.length - 1; i >= 0; i -= 1) {
      const ev = sourceEvents[i];
      if (activeSeq !== undefined && (ev.seq > activeSeq || ev.sim_time_ms > run.sim_time_ms)) {
        if (filter === 'all' && !onlySelected) out.push({ ...ev, payload: {}, causation_id: '' });
        continue;
      }
      if (!matchesTimelineFilter(ev, filter)) continue;
      if (onlySelected && selectedAgentId && !eventInvolvesAgent(ev, selectedAgentId)) continue;
      out.push(ev);
    }
    return out;
  }, [sourceEvents, filter, onlySelected, selectedAgentId, activeSeq, run.sim_time_ms]);

  const displayed = filtered.slice(0, visibleLimit);
  const hiddenCount = Math.max(0, filtered.length - displayed.length);

  return (
    <div className="timeline-panel">
      <div className="timeline-toolbar">
        <Space size={8} wrap>
          <Select
            size="small"
            data-testid="timeline-type-filter"
            aria-label="按事件类型筛选"
            value={filter}
            style={{ width: 136 }}
            virtual={false}
            onChange={(value: TimelineFilter) => { setFilter(value); setVisibleLimit(TIMELINE_PAGE_SIZE); }}
            options={[
              { value: 'all', label: '全部事件' },
              { value: 'dialogue', label: '角色对话' },
              { value: 'notice', label: '活动通知' },
              { value: 'public', label: '公共活动' },
              { value: 'speech', label: '公开发言' },
              { value: 'movement', label: '移动与活动' },
              { value: 'rejected', label: '提案拒绝' },
            ]}
          />
          {selectedAgentId && (
            <label className="timeline-only-selected">
              <Switch size="small" checked={onlySelected} onChange={(checked) => { setOnlySelected(checked); setVisibleLimit(TIMELINE_PAGE_SIZE); }} />
              <span>仅看 {selectedAgentName ?? selectedAgentId}</span>
            </label>
          )}
          {onSelectEvent && allEvents && allEvents.length > 0 && (
            <label className="timeline-only-selected">
              <Switch
                size="small"
                data-testid="replay-show-all-events-switch"
                checked={showFutureEvents}
                onChange={(checked) => { setShowFutureEvents(checked); setVisibleLimit(TIMELINE_PAGE_SIZE); }}
              />
              <span>展示全程事件（便于跳点）</span>
            </label>
          )}
        </Space>
        <Typography.Text type="secondary" className="timeline-count">
          窗口 {sourceEvents.length} / 总计 {totalSeq} 条 · 命中 {filtered.length} 条
        </Typography.Text>
      </div>
      {!displayed.length ? (
        <Empty description="当前筛选条件下暂无事件。" image={Empty.PRESENTED_IMAGE_SIMPLE} />
      ) : (
        <div className="timeline-scroll-box">
          <ol className="event-timeline" data-testid="event-timeline">
            {displayed.map((event) => (
              <li
                key={event.event_id}
                className={onSelectEvent && activeSeq === event.seq ? 'is-replay-active' : undefined}
                data-testid={`event-${event.event_id}`}
                data-command-id={event.causation_id}
                data-event-type={event.type}
                data-seq={event.seq}
                data-sim-time-ms={event.sim_time_ms}
              >
                <div className="event-marker" />
                <div className="event-body">
                  <div className="event-heading">
                    <strong>{event.payload.public_speech ? '公开发言' : eventHeading(event.type)}</strong>
                    <Space size={8}>
                      <span>#{event.seq} · {simTime(event.sim_time_ms)}</span>
                      {onSelectEvent && (
                        <button
                          type="button"
                          className="replay-jump-btn"
                          data-testid={`replay-jump-seq-${event.seq}`}
                          onClick={() => onSelectEvent(event)}
                        >
                          跳至此刻
                        </button>
                      )}
                    </Space>
                  </div>
                  {event.causation_id && eventDescription(event, run) && <p className="notice-text">{eventDescription(event, run)}</p>}
                  {event.causation_id && <Typography.Text type="secondary" className="event-cause">来源 {event.causation_id}</Typography.Text>}
                </div>
              </li>
            ))}
          </ol>
          {hiddenCount > 0 && (
            <div className="timeline-load-more">
              <Button size="small" onClick={() => setVisibleLimit((cur) => cur + TIMELINE_PAGE_SIZE)}>
                展开更早 {Math.min(TIMELINE_PAGE_SIZE, hiddenCount)} 条（剩余 {hiddenCount} 条）
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function RunMetricsCard({ metrics, loading }: { metrics?: RunMetrics; loading: boolean }) {
  const [open, setOpen] = useState(true);
  return (
    <Card
      size="small"
      className="metrics-card"
      data-testid="run-metrics-card"
      title="运行观测（模型 / 降级 / 队列）"
      extra={
        <Space size={8}>
          {metrics && (
            <Tag color={metrics.outbox_unpublished === 0 && metrics.streams.every((s) => s.pending === 0 && (s.lag ?? 0) === 0) ? 'green' : 'gold'}>
              Outbox {metrics.outbox_unpublished}
            </Tag>
          )}
          <Button size="small" type="link" onClick={() => setOpen((v) => !v)}>
            {open ? '收起' : '展开'}
          </Button>
        </Space>
      }
    >
      {open && (
        loading && !metrics ? (
          <Spin size="small" />
        ) : !metrics ? (
          <Typography.Text type="secondary">等待指标采样…</Typography.Text>
        ) : (
          <div className="metrics-grid">
            <div className="metrics-item">
              <span>预算（已用 / 在途 / 上限）</span>
              <strong data-testid="metrics-budget">
                {metrics.budget.used} / {metrics.budget.reserved} / {metrics.budget.max}
              </strong>
            </div>
            <div className="metrics-item">
              <span>模型调用（成功 / 失败 / 超时 / 非法）</span>
              <strong data-testid="metrics-model-calls">
                {metrics.model_calls.succeeded} / {metrics.model_calls.failed} / {metrics.model_calls.timed_out} / {metrics.model_calls.invalid_output}
              </strong>
            </div>
            <div className="metrics-item">
              <span>模型延迟（均值 / P95）</span>
              <strong>
                {metrics.model_calls.avg_latency_ms !== null ? `${metrics.model_calls.avg_latency_ms}ms` : '—'}
                {' / '}
                {metrics.model_calls.p95_latency_ms !== null ? `${metrics.model_calls.p95_latency_ms}ms` : '—'}
              </strong>
            </div>
            <div className="metrics-item">
              <span>决策分布（模型 / 规则 / 规则降级）</span>
              <strong data-testid="metrics-decisions">
                {metrics.decisions.model_decisions} / {metrics.decisions.rule_decisions} / {metrics.decisions.rule_fallbacks}
              </strong>
            </div>
            <div className="metrics-item">
              <span>实时并发（移动中 / 活跃对话 / 在途任务）</span>
              <strong>
                {metrics.moving_agents} / {metrics.active_conversations} / {metrics.decisions.running_jobs}
              </strong>
            </div>
            <div className="metrics-item">
              <span>Redis Streams（pending / lag）</span>
              <strong data-testid="metrics-streams">
                {!metrics.redis_available
                  ? 'Redis 不可用'
                  : metrics.streams.length === 0
                    ? '0 / 0'
                    : metrics.streams.map((s) => `${s.name}:${s.pending}/${s.lag ?? 0}`).join(' · ')}
              </strong>
            </div>
          </div>
        )
      )}
    </Card>
  );
}

export function Workbench({ runId }: { runId: string }) {
  const workbenchMode = useUiStore((value) => value.workbenchMode);
  const setWorkbenchMode = useUiStore((value) => value.setWorkbenchMode);
  const isReplay = workbenchMode === 'replay';

  const connection = useRunUpdates(runId, !isReplay);
  const connected = !isReplay && connection === 'connected';
  const state = useQuery({
    queryKey: ['run', runId], queryFn: ({ signal }) => getRunState(runId, signal),
    enabled: !isReplay,
    refetchInterval: !isReplay && connected ? 500 : false,
    refetchOnWindowFocus: !isReplay && connected,
    refetchOnReconnect: false,
    staleTime: 0,
  });
  const metrics = useQuery({
    queryKey: ['run-metrics', runId],
    queryFn: ({ signal }) => getRunMetrics(runId, signal),
    enabled: !isReplay && connected,
    refetchInterval: !isReplay && connected ? 2_500 : false,
    refetchOnWindowFocus: false,
    staleTime: 1_000,
  });
  const events = useEventFeed(runId, !isReplay && connected);
  const selectedAgentId = useUiStore((value) => value.selectedAgentId);
  const selectAgent = useUiStore((value) => value.selectAgent);
  const focusAndFollowAgent = useUiStore((value) => value.focusAndFollowAgent);
  const followSelectedAgent = useUiStore((value) => value.followSelectedAgent);
  const mapExpanded = useUiStore((value) => value.mapExpanded);

  const [agentQuery, setAgentQuery] = useState('');
  const [tierFilter, setTierFilter] = useState<AgentTierFilter>('all');
  const [statusFilter, setStatusFilter] = useState<AgentStatusFilter>('all');
  const [showAllLocations, setShowAllLocations] = useState(false);

  const replay = useReplayController(runId, isReplay, selectedAgentId);
  const activeRun = isReplay ? replay.run : state.data;

  const selected = activeRun?.agents.find((agent) => agent.agent_id === selectedAgentId)
    ?? activeRun?.agents.find((agent) => agent.name === '陈宇') ?? activeRun?.agents[0];
  const liveAgentDetail = useQuery({
    queryKey: ['agent', runId, selected?.agent_id],
    queryFn: ({ signal }) => getAgent(runId, selected!.agent_id, signal),
    enabled: Boolean(!isReplay && selected && connected),
    refetchInterval: !isReplay ? 2_000 : false,
    refetchOnWindowFocus: !isReplay,
  });
  const replayAgentDetail = replay.selectedAgentDetail;
  const displayedAgentDetail = isReplay ? replayAgentDetail : liveAgentDetail.data;
  const agentDetailPending = isReplay ? replay.selectedAgentLoading : liveAgentDetail.isPending;
  const agentDetailError = !isReplay && liveAgentDetail.isError ? liveAgentDetail.error : null;

  const filteredAgents = useMemo(() => {
    const runData = activeRun;
    if (!runData) return [];
    const q = agentQuery.trim().toLowerCase();
    return runData.agents.filter((agent) => {
      const tier = agent.tier ?? 'core';
      if (tierFilter !== 'all' && tier !== tierFilter) return false;
      if (statusFilter !== 'all' && agentStatusKind(agent) !== statusFilter) return false;
      if (!q) return true;
      const loc = agentLocation(runData, agent).toLowerCase();
      return agent.name.toLowerCase().includes(q)
        || agent.agent_id.toLowerCase().includes(q)
        || loc.includes(q);
    });
  }, [activeRun, agentQuery, statusFilter, tierFilter]);

  if (isReplay) {
    if (replay.metaLoading && !activeRun) {
      return <Card><Spin description="正在载入零 LLM 历史回放元信息…" /></Card>;
    }
    if (replay.metaError || !activeRun) {
      return (
        <Alert
          type="error"
          showIcon
          title="无法载入回放数据"
          description={replay.metaError?.message ?? '未找到对应运行记录'}
          action={
            <Space>
              <Button onClick={replay.refetchMeta}>重试</Button>
              <Button onClick={() => setWorkbenchMode('live')}>返回实时模式</Button>
            </Space>
          }
        />
      );
    }
  } else {
    if (state.isPending) return <Card><Spin description="正在读取当前运行…" /></Card>;
    if (!state.data) return (
      <Alert type="error" showIcon title="无法读取运行" description={state.error?.message}
        action={<Button onClick={() => void state.refetch()}>重新获取</Button>} />
    );
  }

  const run = activeRun!;
  const active = isReplay ? true : (connected && !state.isError);
  const eventItems = isReplay ? replay.visibleEvents : (events.data?.items ?? []);
  const confirmationEvents = isReplay ? [] : confirmationEventsFromFeed(events.data);
  const selectedGoal = selected?.current_goal;
  const coreCount = run.agents.filter((a) => (a.tier ?? 'core') === 'core').length;
  const bgCount = run.agents.length - coreCount;
  const notableLocations = run.locations.filter((loc) => !loc.is_open || (loc.notes && loc.notes.length > 0));
  const displayedLocations = showAllLocations || run.locations.length <= 8
    ? run.locations
    : notableLocations;
  const replaySwitchDisabled = !isReplay && run.last_seq === 0 && (run.status === 'DRAFT' || run.status === 'READY');
  const displaySimTimeMs = isReplay ? replay.currentTimeMs : run.sim_time_ms;
  const displayTotalSeq = isReplay ? replay.totalSeq : (events.data?.lastSeq ?? 0);

  return (
    <Space orientation="vertical" size={24} style={{ width: '100%' }}>
      <Card className="run-overview" styles={{ body: { paddingBlock: 20 } }}>
        <div className="overview-top">
          <div>
            <Typography.Text className="eyebrow">{isReplay ? '历史回放（零 LLM 只读）' : '当前运行'}</Typography.Text>
            <h2>{run.name}</h2>
            <Typography.Text type="secondary" className="trace-id" data-testid="current-run-id">{run.run_id}</Typography.Text>
          </div>
          <div className="overview-actions">
            <Tooltip title={replaySwitchDisabled ? '启动并产生事件后即可进入零 LLM 回放' : ''}>
              <Segmented<WorkbenchMode>
                data-testid="workbench-mode-switch"
                value={workbenchMode}
                onChange={(mode) => {
                  if (mode === 'replay' && replaySwitchDisabled) return;
                  setWorkbenchMode(mode);
                }}
                options={[
                  { value: 'live', label: '实时监控' },
                  { value: 'replay', label: '零 LLM 回放', disabled: replaySwitchDisabled },
                ]}
              />
            </Tooltip>
            {isReplay ? (
              <div className="connection-state" role="status" data-testid="stream-status" data-connection="replay">
                <span className="connection-dot is-replay" />
                只读回放 · 零网络推送
              </div>
            ) : (
              <div className="connection-state" role="status" data-testid="stream-status" data-connection={connection}>
                <span className={`connection-dot ${connection === 'connected' ? 'is-connected' : ''}`} />
                {connectionNames[connection]}
              </div>
            )}
          </div>
        </div>
        {run.campus_clock && <div className="campus-stamp" data-testid="campus-clock">
          {campusStamp(run.campus_clock, displaySimTimeMs)}　·　校园时间 ×{run.campus_clock.time_multiplier}
        </div>}
        <div className="run-stats">
          <div><span>{isReplay ? '回放态运行状态' : '运行状态'}</span><strong data-testid="run-status" data-status={run.status}>{statusNames[run.status]}</strong></div>
          <div><span>{isReplay ? '回放时钟' : '仿真时间'}</span><strong data-testid="sim-time" data-sim-time-ms={Math.floor(displaySimTimeMs)}>{simTime(displaySimTimeMs)}</strong></div>
          <div>
            <span>参与角色</span>
            <strong>
              {run.agents.length}
              <small>{bgCount > 0 ? `名（${coreCount}核/${bgCount}背）` : '名'}</small>
            </strong>
          </div>
          <div>
            <span>{isReplay ? '回放事件游标' : '已同步事件'}</span>
            <strong data-testid="event-cursor">
              {isReplay ? replay.currentSeq : (events.data?.lastSeq ?? 0)}
              <small>{isReplay ? `/${replay.totalSeq}条` : '条'}</small>
            </strong>
          </div>
          {run.budget && (
            <div>
              <span>{isReplay ? '历史模型消耗（回放 0 调用）' : (run.simulation_mode === 'hybrid' ? '模型预算（混合）' : '模型预算（规则）')}</span>
              <strong data-testid="run-budget">
                {run.budget.used}
                <small>
                  /{run.budget.max}
                  {!isReplay && run.budget.reserved > 0 ? ` · 在途${run.budget.reserved}` : ''}
                </small>
              </strong>
            </div>
          )}
        </div>
        {!isReplay && run.recovery_reason && <Alert className="editor-feedback" type="info" showIcon title="服务重启后，运行已暂停。继续前会校验配置。" />}
        {!isReplay && run.rule_status?.status === 'degraded' && <Alert className="editor-feedback" type="warning" showIcon
          title={`规则评估有 ${run.rule_status.failed_jobs} 个失败或被拒任务`} description={run.rule_status.message} />}
        {isReplay ? (
          <ReplayPlayerBar controller={replay} />
        ) : (
          <RunControls runId={runId} status={run.status} events={confirmationEvents} connected={active} />
        )}
      </Card>
      {!isReplay && <RunMetricsCard metrics={metrics.data} loading={metrics.isPending} />}
      {!isReplay && state.isError && <Alert type="warning" showIcon title="运行状态暂时无法刷新，当前展示上次读取的结果。" description={state.error.message} />}
      <Row gutter={[24, 24]}>
        <Col xs={24} lg={mapExpanded ? 24 : 15}>
          <Space orientation="vertical" size={24} style={{ width: '100%' }}>
            <CampusMap
              run={run}
              events={eventItems}
              connected={active}
              selected={selected?.agent_id}
              onSelect={selectAgent}
              replayDrive={isReplay ? replay.replayDrive : undefined}
            />
            {!mapExpanded && (
              <>
                {!isReplay && (
                  <NoticeComposer runId={runId} status={run.status} events={confirmationEvents} connected={active} agents={run.agents} />
                )}
                <Card
                  title={isReplay ? '回放事件时间线（点击可跳转）' : '事件时间线'}
                  extra={!isReplay && (
                    <Button size="small" disabled={!connected} loading={events.isFetching}
                      onClick={() => void events.refetch()}>补拉事件</Button>
                  )}
                >
                  <Typography.Paragraph type="secondary" className="section-intro">
                    {isReplay
                      ? '仅展示截至当前回放游标已发生的事实（防剧透）。点击任意事件右侧「跳至此刻」可定位画布。'
                      : '展示已生效的事实。断线后按事件序号补齐，最新事件在上方。'}
                  </Typography.Paragraph>
                  {!isReplay && events.isError && <Alert type="warning" showIcon title="事件同步暂时失败，将自动重试。" description={events.error.message} />}
                  {!isReplay && events.isPending && connected ? <Spin description="正在补拉事件…" /> : (
                    <EventTimeline
                      events={eventItems}
                      allEvents={isReplay ? replay.allLoadedEvents : undefined}
                      run={run}
                      selectedAgentId={selected?.agent_id}
                      selectedAgentName={selected?.name}
                      totalSeq={displayTotalSeq}
                      onSelectEvent={isReplay ? replay.seekToEvent : undefined}
                      activeSeq={isReplay ? replay.currentSeq : undefined}
                    />
                  )}
                </Card>
              </>
            )}
          </Space>
        </Col>
        <Col xs={24} lg={mapExpanded ? 24 : 9}>
          <Space orientation="vertical" size={24} style={{ width: '100%' }}>
            <Card
              title="校园角色"
              extra={
                <Typography.Text type="secondary" data-testid="agent-filter-count">
                  {filteredAgents.length}/{run.agents.length}名
                </Typography.Text>
              }
            >
              <div className="agent-filter-bar">
                <Input
                  size="small"
                  allowClear
                  data-testid="agent-search-input"
                  aria-label="搜索角色"
                  placeholder="搜索姓名、ID 或地点…"
                  value={agentQuery}
                  onChange={(event) => setAgentQuery(event.target.value)}
                />
                <div className="agent-filter-selects">
                  {bgCount > 0 && (
                    <Select
                      size="small"
                      data-testid="agent-tier-filter"
                      aria-label="按层级筛选"
                      value={tierFilter}
                      style={{ flex: 1 }}
                      virtual={false}
                      onChange={(value: AgentTierFilter) => setTierFilter(value)}
                      options={[
                        { value: 'all', label: `全部层级(${run.agents.length})` },
                        { value: 'core', label: `核心(${coreCount})` },
                        { value: 'background', label: `背景(${bgCount})` },
                      ]}
                    />
                  )}
                  <Select
                    size="small"
                    data-testid="agent-status-filter"
                    aria-label="按状态筛选"
                    value={statusFilter}
                    style={{ flex: 1 }}
                    virtual={false}
                    onChange={(value: AgentStatusFilter) => setStatusFilter(value)}
                    options={[
                      { value: 'all', label: '全部状态' },
                      { value: 'talking', label: '对话中' },
                      { value: 'moving', label: '移动中' },
                      { value: 'activity', label: '活动中' },
                      { value: 'idle', label: '空闲' },
                    ]}
                  />
                </div>
              </div>
              {filteredAgents.length === 0 ? (
                <Empty description="没有匹配的角色。" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              ) : (
                <div className="agent-scroll-box">
                  <div className="agent-grid" data-testid="agent-list">
                    {filteredAgents.map((agent) => {
                      const isSelected = agent.agent_id === selected?.agent_id;
                      const isFollowing = isSelected && followSelectedAgent;
                      return (
                        <div
                          key={agent.agent_id}
                          className={`agent-card-row ${isSelected ? 'is-selected' : ''}`}
                        >
                          <button
                            type="button"
                            aria-pressed={isSelected}
                            aria-label={`查看${agent.name}的记忆`}
                            onClick={() => selectAgent(agent.agent_id)}
                            onDoubleClick={() => focusAndFollowAgent(agent.agent_id)}
                            className="agent-card-main"
                          >
                            {agent.sprite_key ? (
                              <span
                                className="agent-avatar is-sprite"
                                style={spritePortraitStyle(resolveSpriteSheetSpec(agent.sprite_key))}
                                aria-hidden="true"
                              >
                                {agent.emoji && <span className="agent-avatar-emoji">{agent.emoji}</span>}
                              </span>
                            ) : (
                              <span className="agent-avatar">{agent.emoji ?? agent.name.slice(0, 1)}</span>
                            )}
                            <span className="agent-meta">
                              <strong>
                                {agent.name}
                                {(agent.tier ?? 'core') === 'core' && bgCount > 0 && (
                                  <span className="agent-tier-pill">核</span>
                                )}
                              </strong>
                              <small>{agentLocation(run, agent)}</small>
                            </span>
                          </button>
                          <button
                            type="button"
                            className={`agent-locate-btn ${isFollowing ? 'is-following' : ''}`}
                            data-testid={`locate-agent-${agent.agent_id}`}
                            aria-label={`定位并跟随${agent.name}`}
                            title="镜头定位并跟随该角色"
                            onClick={() => focusAndFollowAgent(agent.agent_id)}
                          >
                            {isFollowing ? '跟随中' : '定位'}
                          </button>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
              <div className="location-list" aria-label="校园地点">
                {displayedLocations.map((location) => <Tag key={location.location_id} color={location.is_open ? undefined : 'red'}>
                  {location.name}
                  {location.notes && location.notes.length > 0 ? ` · 便签${location.notes.length}` : ''}
                  {location.is_open ? '' : ' · 关闭'}
                </Tag>)}
                {run.locations.length > 8 && (
                  <Button size="small" type="link" className="location-toggle-btn"
                    onClick={() => setShowAllLocations((cur) => !cur)}>
                    {showAllLocations ? '收起地点列表' : `展开全部 ${run.locations.length} 处地点`}
                  </Button>
                )}
              </div>
            </Card>
            {selected && <Card title={`${selected.name}的状态`} className="agent-detail" data-testid="agent-detail"
              data-agent-id={selected.agent_id} data-location-id={selected.location_id ?? ''} data-action-id={selected.action?.action_id ?? ''}
              extra={
                <Button size="small" type={followSelectedAgent ? 'primary' : 'default'}
                  onClick={() => focusAndFollowAgent(selected.agent_id)}>
                  {followSelectedAgent ? '跟随中' : '定位跟随'}
                </Button>
              }>
              <dl>
                <div><dt>层级</dt><dd>{selected.tier === 'background' ? '背景角色（规则优先）' : '核心角色（混合模型）'}</dd></div>
                <div><dt>位置</dt><dd>{agentLocation(run, selected)}</dd></div>
                {selected.arena_id && <div><dt>所在区域</dt><dd>{selected.arena_id}</dd></div>}
                <div><dt>当前目标</dt><dd>{locationLabel(run, selectedGoal)}</dd></div>
                {selected.is_sleeping && run.campus_clock && selected.expected_wake_at_sim_time_ms != null &&
                  <div><dt>预计醒来</dt><dd>{campusStamp(run.campus_clock, selected.expected_wake_at_sim_time_ms)}</dd></div>}
                {selected.activity_id && <div><dt>活动身份</dt><dd>{agentLocation(run, selected)}</dd></div>}
                {selected.activity_description && <div><dt>当前活动</dt><dd>{selected.emoji ? `${selected.emoji} ` : ''}{selected.activity_description}</dd></div>}
                {selected.chatting_with && <div><dt>对话对象</dt><dd>{agentNameById(run, selected.chatting_with)}</dd></div>}
                {!isReplay && <div><dt>规则评估</dt><dd>{selected.decision_status ? decisionNames[selected.decision_status.status] : '—'}</dd></div>}
                {!isReplay && selected.decision_status?.error_code && <div><dt>失败原因</dt><dd>{selected.decision_status.error_code}</dd></div>}
                <div><dt>上一次生效的决策</dt><dd>{selected.last_decision?.summary ?? '—'}</dd></div>
                {selected.last_decision?.message && <div><dt>最近发言</dt><dd>{selected.last_decision.message}</dd></div>}
              </dl>
            </Card>}
            {mapExpanded && (
              <>
                {!isReplay && (
                  <NoticeComposer runId={runId} status={run.status} events={confirmationEvents} connected={active} agents={run.agents} />
                )}
                <Card
                  title={isReplay ? '回放事件时间线（点击可跳转）' : '事件时间线'}
                  extra={!isReplay && (
                    <Button size="small" disabled={!connected} loading={events.isFetching}
                      onClick={() => void events.refetch()}>补拉事件</Button>
                  )}
                >
                  <Typography.Paragraph type="secondary" className="section-intro">
                    {isReplay
                      ? '仅展示截至当前回放游标已发生的事实（防剧透）。点击任意事件右侧「跳至此刻」可定位画布。'
                      : '展示已生效的事实。断线后按事件序号补齐，最新事件在上方。'}
                  </Typography.Paragraph>
                  {!isReplay && events.isError && <Alert type="warning" showIcon title="事件同步暂时失败，将自动重试。" description={events.error.message} />}
                  {!isReplay && events.isPending && connected ? <Spin description="正在补拉事件…" /> : (
                    <EventTimeline
                      events={eventItems}
                      allEvents={isReplay ? replay.allLoadedEvents : undefined}
                      run={run}
                      selectedAgentId={selected?.agent_id}
                      selectedAgentName={selected?.name}
                      totalSeq={displayTotalSeq}
                      onSelectEvent={isReplay ? replay.seekToEvent : undefined}
                      activeSeq={isReplay ? replay.currentSeq : undefined}
                    />
                  )}
                </Card>
              </>
            )}
            {!!run.activities?.length && <Card title="校园活动" className="public-activities">
              {run.activities.map(item => <ActivityDetails key={item.activity_id} run={run} item={item}
                seek={isReplay ? replay.seekToEvent : undefined} />)}
            </Card>}
            {selected && <Card title={isReplay ? `${selected.name}的参考日程` : `${selected.name}的后续日程`} extra={<Tag>{displayedAgentDetail?.schedule?.length ?? 0}条</Tag>}>
              {agentDetailPending ? <Spin description="正在读取日程…" />
                : !displayedAgentDetail?.schedule?.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办后续日程。" />
                  : <ul className="memory-list" data-testid="agent-schedule-list">
                    {displayedAgentDetail.schedule.map((item) => <li key={item.schedule_id}>
                      <p>
                        <strong>{run?.campus_clock ? campusTime(run.campus_clock, item.at_sim_time_ms).replace('T', ' ') : simTime(item.at_sim_time_ms)}</strong>
                        {' · '}
                        {item.target_location_name ?? locationLabel(run, item.target_location_id)}
                        {' '}
                        <Tag color={priorityColors[item.priority]}>优先级：{priorityNames[item.priority]}</Tag>
                      </p>
                      {item.description && <span>{item.description}</span>}
                    </li>)}
                  </ul>}
            </Card>}
            <Card
              title={selected ? (isReplay ? `${selected.name}的历史记忆（截至 #${replay.currentSeq}）` : `${selected.name}的观察记忆`) : '观察记忆'}
              extra={<Tag>{displayedAgentDetail?.memories.length ?? 0}条</Tag>}
            >
              <Typography.Paragraph type="secondary" className="section-intro">
                {isReplay
                  ? '仅展示截至当前回放事件序号已形成的记忆（零 LLM、无未来剧透）。'
                  : '选择角色，查看其从通知与交流中获得的信息。'}
              </Typography.Paragraph>
              {agentDetailError && <Alert type="warning" showIcon title="记忆暂时无法刷新，将自动重试。" description={agentDetailError.message} />}
              {agentDetailPending && selected ? <Spin description="正在读取记忆…" />
                : !displayedAgentDetail?.memories.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={isReplay ? '截至该时刻暂无观察记忆。' : '暂时没有观察记忆。通知生效后请稍候。'} />
                  : <ul className="memory-list" data-testid="memory-list">
                    {displayedAgentDetail.memories.map((memory) => <li key={memory.memory_id}>
                      <p>{memory.content}</p>
                      <span>
                        {run?.campus_clock ? campusTime(run.campus_clock, memory.sim_time_ms).replace('T', ' ') : simTime(memory.sim_time_ms)}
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
