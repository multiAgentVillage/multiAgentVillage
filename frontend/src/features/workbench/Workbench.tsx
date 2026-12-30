import { getMap } from '../../api/maps';
import { ModelStatus } from './PersonalModel';
import { ActivityDetails } from './ActivityDetails';
import type { PublicSpeech } from '../../api/simulation';
import { campusStamp, campusTime } from './campus-time';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Empty, Input, Segmented, Select, Space, Spin, Switch, Tag, Typography } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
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
import { RestrictedRun, useAccessMode } from './useAccessMode';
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
type AgentTierFilter = 'all' | 'core' | 'background' | 'player';
type TimelineFilter = 'objects' | 'public' | 'speech' | 'all' | 'dialogue' | 'notice' | 'movement' | 'rejected';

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
  if (agent.action) return agent.action.to_location_id ? `前往${locationLabel(run, agent.action.to_location_id)}` : '前往选中位置';
  if (agent.tier === 'player' && !agent.location_id && !agent.chatting_with) return agent.arena_id ?? '校园内';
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
  if (type === 'ObjectPlaced') return '投放物体';
  if (type === 'ObjectObserved') return '发现物体';
  if (type === 'ObjectMoved') return '物体互动';
  if (type === 'ObjectRemoved') return '移除物体';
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
  if (event.type.startsWith('Object') && typeof payload.name === 'string') {
    const verb = event.type === 'ObjectObserved' ? '发现' : event.type === 'ObjectPlaced' ? '投放'
      : event.type === 'ObjectRemoved' ? '移除' : payload.action === 'PICK_UP' ? '拾起'
        : payload.hidden === true ? '藏好' : '放下';
    const where = typeof payload.tile_x === 'number' ? ` · 格位 (${payload.tile_x}, ${payload.tile_y})` : '';
    return `${agent ?? '观察者'}${verb}「${payload.name}」${where}`;
  }
  const location = (key: string) => {
    const id = payload[key];
    return typeof id === 'string' ? locationLabel(run, id) : '—';
  };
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
    if (Array.isArray(payload.target_tile)) return `${agent ?? '玩家'}前往格子（${payload.target_tile.join('，')}）。`;
    return payload.replaces_action_id
      ? `${agent ?? '角色'}从途中改道前往${location('to_location_id')}。`
      : `${agent ?? '角色'}从${location('from_location_id')}前往${location('to_location_id')}。`;
  }
  if (event.type === 'ActionCompleted') {
    const actionType = typeof payload.type === 'string' ? payload.type : '行动';
    return `${agent ?? '角色'}结束了 ${actionType}（位于${location('location_id')}）。`;
  }
  if (event.type === 'AgentArrived') return payload.location_id == null
    ? `${agent ?? '玩家'}抵达选中位置。` : `${agent ?? '角色'}抵达${location('location_id')}。`;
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
  if (filter === 'objects') return event.type.startsWith('Object');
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
              ...(run.object_settings?.enabled || run.world_objects?.length
                ? [{ value: 'objects' as const, label: '物体互动' }] : []),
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
      title="运行观测"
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

export function Workbench({runId,home,switchMode:setWorkbenchMode}: {runId:string;home:()=>void;switchMode:(mode:WorkbenchMode)=>void}) {
  const access = useAccessMode();
  const accessLoaded = access.loaded;
  const workbenchMode = useUiStore((value) => value.workbenchMode);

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
  const clockNode = useRef<HTMLElement>(null);
  const [group,setGroup]=useState<string[]>([]);
  const [speech,showSpeech]=useState<string>();
  const [hint,setHint]=useState<DomainEvent>();
  const highWater=useRef<number|undefined>(undefined);
  const [panel,pick]=useState('');
  const [tab,changeTab]=useState('概况');
  const [density,setDensity]=useState(0);
  const [location,setLocation]=useState<{id:string}>();
  const [replayMenu,setReplayMenu]=useState(false);
  const [folioPos, setFolioPos] = useState<{ x: number; y: number } | null>(null);
  const [folioWidth, setFolioWidth] = useState(368);
  const [folioInteracting, setFolioInteracting] = useState<'drag' | 'resize' | null>(null);
  const folioRef = useRef<HTMLElement | null>(null);
  function inspect(id:string){selectAgent(id);pick('档案');changeTab('概况')}
  useEffect(() => {
    const onResize = () => {
      if (window.innerWidth <= 620) return;
      const maxW = Math.max(300, Math.min(540, window.innerWidth - 120));
      setFolioWidth((w) => Math.min(w, maxW));
      setFolioPos((pos) => {
        if (!pos || !folioRef.current) return pos;
        const rect = folioRef.current.getBoundingClientRect();
        return {
          x: Math.max(12, Math.min(pos.x, window.innerWidth - rect.width - 12)),
          y: Math.max(58, Math.min(pos.y, Math.max(58, window.innerHeight - 220))),
        };
      });
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  function startFolioDrag(event: React.PointerEvent<HTMLElement>) {
    if (event.button !== 0 || window.innerWidth <= 620) return;
    if ((event.target as Element).closest('button,a,input,select')) return;
    const el = folioRef.current;
    if (!el) return;
    event.preventDefault();
    const rect = el.getBoundingClientRect();
    const startX = event.clientX;
    const startY = event.clientY;
    const origX = rect.left;
    const origY = rect.top;
    const w = rect.width;
    const h = rect.height;
    let moved = false;
    const target = event.currentTarget;
    target.setPointerCapture?.(event.pointerId);
    setFolioInteracting('drag');
    const onMove = (e: PointerEvent) => {
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      moved = true;
      const maxY = Math.max(58, window.innerHeight - Math.min(Math.max(h, 160), 240) - 18);
      const nx = Math.max(12, Math.min(window.innerWidth - w - 12, origX + dx));
      const ny = Math.max(58, Math.min(maxY, origY + dy));
      setFolioPos({ x: Math.round(nx), y: Math.round(ny) });
    };
    const onEnd = () => {
      setFolioInteracting(null);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onEnd);
      window.removeEventListener('pointercancel', onEnd);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onEnd);
    window.addEventListener('pointercancel', onEnd);
  }
  function startFolioResize(event: React.PointerEvent<HTMLDivElement>, edge: 'left' | 'right') {
    if (event.button !== 0 || window.innerWidth <= 620) return;
    const el = folioRef.current;
    if (!el) return;
    event.preventDefault();
    event.stopPropagation();
    const rect = el.getBoundingClientRect();
    const startX = event.clientX;
    const startW = rect.width;
    const startLeft = rect.left;
    const wasFloating = Boolean(folioPos);
    const maxW = Math.max(300, Math.min(540, window.innerWidth - 120));
    setFolioInteracting('resize');
    const onMove = (e: PointerEvent) => {
      const dx = e.clientX - startX;
      const edgeMax = edge === 'right'
        ? Math.max(300, Math.min(maxW, window.innerWidth - startLeft - 12))
        : (wasFloating ? Math.max(300, Math.min(maxW, startLeft + startW - 12)) : maxW);
      const rawW = edge === 'left' ? startW - dx : startW + dx;
      const nextW = Math.round(Math.max(300, Math.min(edgeMax, rawW)));
      setFolioWidth(nextW);
      if (wasFloating && edge === 'left') {
        const rightEdge = startLeft + startW;
        const nx = Math.max(12, Math.min(window.innerWidth - nextW - 12, rightEdge - nextW));
        setFolioPos((cur) => cur ? { ...cur, x: Math.round(nx) } : cur);
      }
    };
    const onEnd = () => {
      setFolioInteracting(null);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onEnd);
      window.removeEventListener('pointercancel', onEnd);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onEnd);
    window.addEventListener('pointercancel', onEnd);
  }
  useEffect(()=>{
    function escape(e:KeyboardEvent){
      if(document.querySelector('.ant-modal-wrap:not([style*="display: none"])')||e.key!=='Escape'||(e.target as Element)?.closest('input,textarea,.ant-select,[contenteditable=true]'))return;
      if(panel){pick('');e.preventDefault()}
      else if(isReplay){replay.pause();setReplayMenu(!replayMenu);e.preventDefault()}
    }
    window.addEventListener('keydown',escape,true);
    return ()=>window.removeEventListener('keydown',escape,true);
  });

  const [agentQuery, setAgentQuery] = useState('');
  const [tierFilter, setTierFilter] = useState<AgentTierFilter>('all');
  const [statusFilter, setStatusFilter] = useState<AgentStatusFilter>('all');


  const replayDetailMode = panel !== '档案' ? 'none' : tab === '记忆' ? 'memory' : tab === '日程' ? 'schedule' : 'none';
  const replay = useReplayController(runId, isReplay, panel==='档案'?selectedAgentId:undefined, replayDetailMode);
  const activeRun = isReplay ? replay.run : state.data;
  const mapId = activeRun?.map_id;
  const map = useQuery({
    queryKey: ['map', mapId],
    queryFn: ({signal}) => getMap(mapId!, signal),
    enabled: !!mapId && panel === '地点',
    staleTime: Infinity,
  });
  const spot = map.data?.spots.find(s => s.location_id === location?.id);

  useEffect(()=>{
    const current=events.data;
    if(isReplay||!current)return;
    const from=highWater.current??current.lastSeq;
    highWater.current=current.lastSeq;
    const latest=current.items.slice().reverse().find(e=>e.seq>from&&(e.payload.public_speech||['NoticePublished','ActivityTimeChanged'].includes(e.type) || (e.type==='ActionStarted' && e.payload.activity_id && e.payload.activity_role==='host')));
    if(latest)setHint(latest);
  },[events.data,isReplay]);
  useEffect(()=>{if(hint){const timer=setTimeout(()=>setHint(undefined),5200);return ()=>clearTimeout(timer)}},[hint]);
  const selected = activeRun?.agents.find((agent) => agent.agent_id === selectedAgentId);
  const liveAgentDetail = useQuery({
    queryKey: ['agent', runId, selected?.agent_id],
    queryFn: ({ signal }) => getAgent(runId, selected!.agent_id, signal),
    enabled: Boolean(!isReplay && panel==='档案' && selected && connected),
    refetchInterval: !isReplay ? 2_000 : false,
    refetchOnWindowFocus: !isReplay,
  });
  const replayAgentDetail = replay.selectedAgentDetail;
  const displayedAgentDetail = isReplay ? replayAgentDetail : liveAgentDetail.data;
  const displayedSchedule = isReplay ? replay.selectedAgentSchedule : liveAgentDetail.data?.schedule;
  const schedulePending = isReplay
    ? (replay.selectedAgentSchedule === undefined && replay.selectedAgentLoading)
    : (liveAgentDetail.isPending && !liveAgentDetail.data);
  const agentDetailPending = isReplay ? replay.selectedAgentLoading : (liveAgentDetail.isPending && !liveAgentDetail.data);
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
    if (state.isPending) return <Card><Button onClick={home}>主菜单</Button><Spin description="正在读取当前运行…" /></Card>;
    if (!state.data) return (
      <Alert type="error" showIcon title="无法读取运行" description={state.error?.message}
        action={<Space><Button onClick={home}>主菜单</Button><Button onClick={() => void state.refetch()}>重新获取</Button></Space>} />
    );
  }

  const run = activeRun!;
  const overBudget = !!access.teacher && run.simulation_mode === 'hybrid' &&
    (!access.teacher.max_requests || !run.budget || run.budget.max > access.teacher.max_requests);
  const readOnly = access.readOnly || overBudget;
  const active = isReplay ? true : (connected && !state.isError);
  const eventItems = isReplay ? replay.visibleEvents : (events.data?.items ?? []);
  const confirmationEvents = isReplay ? [] : confirmationEventsFromFeed(events.data);
  const selectedGoal = selected?.current_goal;
  const coreCount = run.agents.filter((a) => (a.tier ?? 'core') === 'core').length;
  const bgCount = run.agents.filter(a => a.tier === 'background').length;
  const hasPlayer = run.agents.some(a => a.tier === 'player');
  const replaySwitchDisabled = !isReplay && run.last_seq === 0 && (run.status === 'DRAFT' || run.status === 'READY');
  const displaySimTimeMs = isReplay ? replay.currentTimeMs : run.sim_time_ms;
  const displayTotalSeq = isReplay ? replay.totalSeq : (events.data?.lastSeq ?? 0);

  const speaking=eventItems.find(e=>e.event_id===speech);
  const publicId=(speaking?.payload.public_speech as PublicSpeech|undefined)?.activity_id;
  const conversation=speaking?.payload.conversation_id;
  const past=isReplay&&panel==='对话'?replay.allLoadedEvents.filter(e=>e.seq<=replay.currentSeq&&e.sim_time_ms<=replay.currentTimeMs):eventItems;
  const night=run.campus_clock && [0,1,2,3,4,5,18,19,20,21,22,23].includes(Number(campusTime(run.campus_clock,displaySimTimeMs).slice(11,13)));
  const folioStyle: React.CSSProperties = {
    ['--folio-w' as string]: `${folioWidth}px`,
    ...(folioPos
      ? {
          left: `${folioPos.x}px`,
          top: `${folioPos.y}px`,
          right: 'auto',
          bottom: 'auto',
          maxHeight: `min(76vh, calc(100dvh - ${folioPos.y + 18}px))`,
        }
      : {}),
  };
  return <RestrictedRun.Provider value={overBudget}><main className={'game '+(night?'night ':'')+(panel?(folioPos?'with-panel panel-floating ':'with-panel '):'')+(isReplay?'historical ':'')+['standard','light','clean'][density]}>
    <CampusMap run={run} cleanView={density === 2} allowActions={accessLoaded && !readOnly && !isReplay} events={eventItems} connected={active} selected={selected?.agent_id}
      onSelect={inspect} replayDrive={isReplay?replay.replayDrive:undefined} destination={location}
      onGroup={ids=>{setGroup(ids);pick('同处人物')}}
      onSpeech={id=>{showSpeech(id);pick('对话')}}
      onFrameTime={ms=>{
        const node = clockNode.current;
        if (!node || !run.campus_clock) return;
        const stamp = campusStamp(run.campus_clock, ms)+'　×'+run.campus_clock.time_multiplier;
        if (node.textContent !== stamp) node.textContent = stamp;
      }}
      onBlank={()=>{selectAgent(undefined);pick('')}}/>
    {hint&&<div className="important"><button onClick={()=>{
      const who=(hint.payload.public_speech as PublicSpeech|undefined)?.speaker_agent_id;
      if(who){focusAndFollowAgent(who);showSpeech(hint.event_id);pick('对话')}
      else if(hint.payload.activity_id)pick('活动');
      else pick('事件');
      setHint(undefined);
    }}>{hint.payload.public_speech?'公开发言':eventHeading(hint.type)} · 查看</button>
    <button onClick={()=>setHint(undefined)}>×</button></div>}
    <header className="hud">
      {isReplay?<Button onClick={()=>{replay.pause();setReplayMenu(true)}}>☰ 回放</Button>:
        <RunControls runId={runId} status={run.status} events={confirmationEvents} connected={active} home={home}/>}
      <strong ref={clockNode} data-testid="campus-clock">{run.campus_clock?campusStamp(run.campus_clock,displaySimTimeMs)+'　×'+run.campus_clock.time_multiplier:simTime(displaySimTimeMs)}</strong>
      <span>{isReplay?'只读回放':statusNames[run.status]}</span>
      {readOnly && !isReplay && <span className="readonly-pill" data-testid="hud-readonly-badge">{overBudget ? '超过助教限额 · 只读' : '只读演示'}</span>}
      {!isReplay && <span className={'signal '+(active?'online':'')} role="status"
        title={connectionNames[connection]}>{active?'● 已连接':'○ 同步中断'}</span>}
      {!isReplay&&run.simulation_mode==='hybrid'&&run.budget&&<span>预算 {run.budget.used} / {run.budget.max}</span>}
      <Button onClick={()=>{pick('');setDensity((density+1)%3)}}>{['标准','轻量','纯净'][density]}</Button>
    </header>
    {!isReplay&&!readOnly&&!access.teacher&&run.simulation_mode==='hybrid'&&panel!=='监控'&&<div className="key-warning"><ModelStatus runId={runId} expanded={false}/></div>}
    <div className="warnings">
      {!isReplay&&!active&&<Alert type="warning" title={connectionNames[connection]+' · 画面已冻结'}/>}
      {!isReplay&&run.budget&&run.simulation_mode==='hybrid'&&run.budget.used>=run.budget.max&&<Alert type="warning" title="模型预算已用尽"/>}
        {!isReplay && run.recovery_reason && <Alert className="editor-feedback" type="info" showIcon title="服务重启后，运行已暂停。继续前会校验配置。" />}
        {!isReplay && run.rule_status?.status === 'degraded' && <Alert className="editor-feedback" type="warning" showIcon
          title={`规则评估有 ${run.rule_status.failed_jobs} 个失败或被拒任务`} description={run.rule_status.message} />}

    </div>
    <nav className="rail">
      {['人物','地点','活动','事件',...(!isReplay?['通知']:[]),'监控'].map(name=>
        <button key={name} aria-pressed={panel===name} onClick={()=>pick(panel===name?'':name)}>{name}</button>)}
    </nav>
    {isReplay&&<ReplayPlayerBar controller={replay}/>}
    {replayMenu&&<aside className="replay-menu"><Button onClick={()=>setReplayMenu(false)}>返回回放</Button><Button onClick={home}>返回主菜单</Button></aside>}
    {panel&&<aside
      ref={folioRef}
      className={`folio${folioPos?' is-floating':''}${folioInteracting?' is-interacting':''}`}
      data-floating={folioPos ? 'true' : 'false'}
      style={folioStyle}
    >
      <div
        className="folio-resize is-left"
        role="separator"
        aria-orientation="vertical"
        aria-label="拖拽调节浮窗宽度"
        onPointerDown={(e) => startFolioResize(e, 'left')}
      />
      {folioPos && (
        <div
          className="folio-resize is-right"
          role="separator"
          aria-orientation="vertical"
          aria-label="拖拽调节浮窗宽度"
          onPointerDown={(e) => startFolioResize(e, 'right')}
        />
      )}
      <header onPointerDown={startFolioDrag} onDoubleClick={() => setFolioPos(null)} title="按住拖动位置，双击复归默认位置">
        <div className="folio-title">
          <span className="folio-grip" aria-hidden="true">⋮⋮</span>
          <strong>{panel}</strong>
        </div>
        <div className="folio-actions">
          <Button size="small" onClick={()=>pick('')}>收起 ×</Button>
        </div>
      </header>
      <div className="folio-body" key={panel}>
      {panel==='同处人物'&&run.agents.filter(a=>group.includes(a.agent_id)).map(a=>
        <button className="place-link" key={a.agent_id} onClick={()=>inspect(a.agent_id)}
          onDoubleClick={()=>focusAndFollowAgent(a.agent_id)}>{a.name}　{agentLocation(run,a)}</button>)}
      {panel==='对话'&&<>
        {!speaking&&<p>该消息不在当前事件窗口内。</p>}
        {publicId?run.activities?.filter(a=>a.activity_id===publicId).map(item=>
          <ActivityDetails key={item.activity_id} run={run} item={item} initiallyOpen seek={isReplay?replay.seekToEvent:undefined}/>):
          past.filter(e=>e.type==='MessageDelivered'&&(conversation?e.payload.conversation_id===conversation:e.event_id===speech))
          .map(e=><p key={e.event_id}>{eventDescription(e,run)}</p>)}
        <Button onClick={()=>pick('事件')}>查看事件记录</Button>
      </>}
      {panel==='监控'&&<>
        {!isReplay&&!readOnly&&!access.teacher&&run.simulation_mode==='hybrid'&&<ModelStatus runId={runId} expanded/>}
        <h3>{run.name}</h3><small data-testid="current-run-id">{run.run_id}</small>
        <Button disabled={replaySwitchDisabled} onClick={()=>setWorkbenchMode(isReplay?'live':'replay')}>{isReplay?'返回实时':'查看历史回放'}</Button>
        <div data-testid="stream-status" data-connection={isReplay?'replay':connection}>{isReplay?'只读':connectionNames[connection]}</div>
        <div className="run-stats">
          <div><span>{isReplay ? '回放态运行状态' : '运行状态'}</span><strong data-testid="run-status" data-status={run.status}>{statusNames[run.status]}</strong></div>
          <div><span>{isReplay ? '回放时钟' : '仿真时间'}</span><strong data-testid="sim-time" data-sim-time-ms={Math.floor(displaySimTimeMs)}>{simTime(displaySimTimeMs)}</strong></div>
          <div>
            <span>参与角色</span>
            <strong>
              {run.agents.length}
              <small>{hasPlayer ? `名（${coreCount}核/${bgCount}背/1玩家）` : bgCount > 0 ? `名（${coreCount}核/${bgCount}背）` : '名'}</small>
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

        {!isReplay && <RunMetricsCard metrics={metrics.data} loading={metrics.isPending}/>}
      </>}
      {panel==='通知'&&!isReplay&&<NoticeComposer runId={runId} status={run.status} events={confirmationEvents} connected={active} agents={run.agents}/>}
      {panel==='地点' && spot && <Card title={spot.name}>
        {spot.info_text && <p>{spot.info_text}</p>}
        <p>{map.data?.arenas.find(a=>a.arena_id===spot.arena_id)?.name}　{spot.capacity!=null?'容量 '+spot.capacity:''}</p>
        {run.agents.filter(a=>a.location_id===spot.location_id).map(a=>
          <Button key={a.agent_id} onClick={()=>inspect(a.agent_id)}>{a.name}</Button>)}
        {run.locations.find(l=>l.location_id===spot.location_id)?.notes?.map(n=>
          <p key={n.note_id}>{agentNameById(run,n.author_agent_id)} · {n.text}</p>)}
      </Card>}
      {panel==='地点'&&run.locations.map(loc=><button className="place-link" key={loc.location_id}
        aria-pressed={location?.id===loc.location_id} onClick={e=>{
          setLocation({id:loc.location_id});
          e.currentTarget.closest('.folio-body')?.scrollTo(0,0);
          if(window.innerWidth<700)pick('');
        }}>{loc.name} {loc.is_open?'':' · 关闭'} {loc.notes?.length?' · 便签 '+loc.notes.length:''}</button>)}
      {panel==='事件'&&(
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
      )}
      {panel==='人物'&&(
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
                  {(bgCount > 0 || hasPlayer) && (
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
                        ...(hasPlayer ? [{ value: 'player' as const, label: '玩家' }] : []),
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
                            onClick={() => inspect(agent.agent_id)}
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
            </Card>)}
      {panel==='活动'&&<>
         {!run.activities?.length&&<Empty description="暂无活动"/>}
            {!!run.activities?.length && <Card title="校园活动" className="public-activities">
              {run.activities.map(item => <ActivityDetails key={item.activity_id} run={run} item={item}
                seek={isReplay ? replay.seekToEvent : undefined} />)}
            </Card>}
      </>}
      {panel==='档案'&&<>
            {selected && <Card title={`${selected.name}的状态`} className="agent-detail" data-testid="agent-detail"
              data-agent-id={selected.agent_id} data-location-id={selected.location_id ?? ''} data-action-id={selected.action?.action_id ?? ''}
              extra={
                <Button size="small" type={followSelectedAgent ? 'primary' : 'default'}
                  onClick={() => focusAndFollowAgent(selected.agent_id)}>
                  {followSelectedAgent ? '跟随中' : '定位跟随'}
                </Button>
              }>
              <Segmented value={tab} onChange={changeTab} options={['概况','日程','记忆','决策']}/>
              <dl hidden={tab!=='概况' && tab!=='决策'}>
                {tab==='概况' && <>
                <div><dt>层级</dt><dd>{selected.tier === 'player' ? '玩家（手动控制）' : selected.tier === 'background' ? '背景角色（规则优先）' : '核心角色（混合模型）'}</dd></div>
                <div><dt>位置</dt><dd>{agentLocation(run, selected)}</dd></div>
                {selected.arena_id && <div><dt>所在区域</dt><dd>{selected.arena_id}</dd></div>}
                <div><dt>当前目标</dt><dd>{locationLabel(run, selectedGoal)}</dd></div>
                {selected.is_sleeping && run.campus_clock && selected.expected_wake_at_sim_time_ms != null &&
                  <div><dt>预计醒来</dt><dd>{campusStamp(run.campus_clock, selected.expected_wake_at_sim_time_ms)}</dd></div>}
                {selected.activity_id && <div><dt>活动身份</dt><dd>{agentLocation(run, selected)}</dd></div>}
                {selected.activity_description && <div><dt>当前活动</dt><dd>{selected.emoji ? `${selected.emoji} ` : ''}{selected.activity_description}</dd></div>}
                {selected.chatting_with && <div><dt>对话对象</dt><dd>{agentNameById(run, selected.chatting_with)}</dd></div>}
                </>}{tab==='决策'&&<>{!isReplay && <div><dt>规则评估</dt><dd>{selected.decision_status ? decisionNames[selected.decision_status.status] : '—'}</dd></div>}
                {!isReplay && selected.decision_status?.error_code && <div><dt>失败原因</dt><dd>{selected.decision_status.error_code}</dd></div>}
                <div><dt>上一次生效的决策</dt><dd>{selected.last_decision?.summary ?? '—'}</dd></div>
                {selected.last_decision?.message && <div><dt>最近发言</dt><dd>{selected.last_decision.message}</dd></div>}
              </>}</dl>
            </Card>}
        {tab==='日程'&&<>
            {selected && <Card title={isReplay ? `${selected.name}的参考日程` : `${selected.name}的后续日程`} extra={<Tag>{displayedSchedule?.length ?? 0}条</Tag>}>
              {schedulePending ? <Spin description="正在读取日程…" />
                : !displayedSchedule?.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办后续日程。" />
                  : <ul className="memory-list" data-testid="agent-schedule-list">
                    {displayedSchedule.map((item) => <li key={item.schedule_id}>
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
        </>}
        {tab==='记忆'&&(
            <Card
              title={selected ? (isReplay ? `${selected.name}的历史记忆（截至 #${replay.currentSeq}）` : `${selected.name}的观察记忆`) : '观察记忆'}
              extra={<Tag>{displayedAgentDetail?.memories.length ?? 0}条</Tag>}
            >
              <Typography.Paragraph type="secondary" className="section-intro">
                {isReplay
                  ? '只展示此刻已形成的记忆。旧存档未记录重评历史，重要度可能是最终值。'
                  : '查看角色的亲历、听到的说法和个人判断。个人判断可能随新经历改变。'}
              </Typography.Paragraph>
              {agentDetailError && <Alert type="warning" showIcon title="记忆暂时无法刷新，将自动重试。" description={agentDetailError.message} />}
              {agentDetailPending && selected ? <Spin description="正在读取记忆…" />
                : isReplay && replay.selectedAgentUnavailable ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前离线回放未连接历史记忆接口。" />
                  : !displayedAgentDetail?.memories.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={isReplay ? '截至该时刻暂无观察记忆。' : '暂时没有观察记忆。通知生效后请稍候。'} />
                  : <ul className="memory-list" data-testid="memory-list">
                    {displayedAgentDetail.memories.map((memory) => <li key={memory.memory_id} data-source-event-id={memory.source_event_id}>
                      <p>{memory.category && <Tag color="cyan">{memory.category}</Tag>}{memory.content}</p>
                      <span>
                        {run?.campus_clock ? campusTime(run.campus_clock, memory.sim_time_ms).replace('T', ' ') : simTime(memory.sim_time_ms)}
                        {typeof memory.importance === 'number' && memory.importance > 0 ? ` · 重要度 ${memory.importance}/10` : ''}
                      </span>
                    </li>)}
                  </ul>}
            </Card>
        )}
      </>}
      </div>
    </aside>}
  </main></RestrictedRun.Provider>;
}
