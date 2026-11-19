/** Explicit browser-only demo transport. Never imported unless ?mock=1 is selected. */
import type { CampusConfig, CommandReceipt, ControlRequest, DomainEvent, Experiment, JsonValue, Memory, NoticeRequest, Route, RunState } from '../api/simulation';
import { agentPosition } from '../features/workbench/motion.ts';
import { campusTemplate, fixedSnapshot } from './fixtures.ts';

interface DemoRun { state: RunState; config: CampusConfig; events: DomainEvent[]; receipts: Record<string, CommandReceipt>; intents: Record<string, string>; memories: Record<string, Memory[]>; completed: string[]; anchor: number; started: boolean }
interface Database { experiments: Record<string, Experiment>; creationIntents: Record<string, string>; runs: Record<string, DemoRun> }
const storageKey = 'campus-w2-mock-v1';
function initial(): Database {
  const db: Database = { experiments: { 'demo-experiment': { experiment_id: 'demo-experiment', name: campusTemplate.name, config: structuredClone(campusTemplate), updated_at: new Date().toISOString() } }, creationIntents: {}, runs: {} };
  for (const status of ['DRAFT', 'READY', 'RUNNING', 'PAUSED', 'FINISHED'] as const) {
    const state = fixedSnapshot(status);
    db.runs[state.run_id] = { state, config: structuredClone(campusTemplate), events: [], receipts: {}, intents: {}, memories: {}, completed: [], anchor: Date.now(), started: ['RUNNING', 'PAUSED', 'FINISHED'].includes(status) };
  }
  const recovery = structuredClone(db.runs['demo-paused']); recovery.state.run_id = 'demo-recovery'; recovery.state.name = '重启恢复 · 首次继续'; recovery.state.recovery_reason = 'restart_recovery'; recovery.state.sim_time_ms = 0; recovery.state.agents = fixedSnapshot('DRAFT').agents; recovery.started = false;
  db.runs['demo-recovery'] = recovery;
  const degraded = structuredClone(db.runs['demo-paused']); degraded.state.run_id = 'demo-degraded'; degraded.state.name = '规则任务故障摘要'; degraded.state.rule_status = { mode: 'rule', status: 'degraded', failed_jobs: 1, message: 'Mock：规则任务重试已用尽，请联系运行维护同学。' }; degraded.state.agents[0].decision_status = { status: 'failed', source: 'rule', summary: '任务失败', error_code: 'mock_worker_failure' }; db.runs['demo-degraded'] = degraded;
  const legacy = structuredClone(db.runs['demo-running']); legacy.state.run_id = 'demo-legacy'; legacy.state.name = 'W1 旧演示（含操场）'; legacy.state.routes = []; legacy.config.schema_version = 1; legacy.state.locations[0].name = '操场'; legacy.state.locations[0].location_id = 'playground'; legacy.state.agents.forEach(a => { if (a.location_id === 'dormitory') { a.location_id = 'playground'; a.location_name = '操场'; } a.action = null; }); db.runs['demo-legacy'] = legacy;
  return db;
}
let database: Database;
let persisted = false;
try { persisted = !!localStorage.getItem(storageKey); database = JSON.parse(localStorage.getItem(storageKey) ?? 'null') as Database || initial(); } catch { database = initial(); }
// Reload models restart recovery; do not count time spent with the page closed.
if (persisted) for (const r of Object.values(database.runs)) {
  r.anchor = Date.now();
  if (!['FINISHED', 'FAILED'].includes(r.state.status)) {
    const previous = r.state.status;
    r.state.status = 'PAUSED'; r.state.recovery_reason = 'restart_recovery';
    if (previous !== 'PAUSED') event(r, 'RunPaused', 'mock-restart', { reason: 'restart_recovery', recovered_from: previous });
  }
}
// The first load must retain the fixed RUNNING scene.
if (!persisted) database = initial();
function persist() { try { localStorage.setItem(storageKey, JSON.stringify(database)); } catch { /* Storage is optional. */ } }
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
function event(r: DemoRun, type: string, command: string, payload: Record<string, JsonValue> = {}) {
  const e: DomainEvent = { event_id: crypto.randomUUID(), run_id: r.state.run_id, seq: ++r.state.last_seq, type, schema_version: 1, sim_time_ms: r.state.sim_time_ms, occurred_at: new Date().toISOString(), correlation_id: command, causation_id: command, payload };
  r.events.push(e); return e;
}
function pathTo(config: CampusConfig, from: string, to: string): Route[] {
  const queue: { id: string; cost: number; edges: Route[] }[] = [{ id: from, cost: 0, edges: [] }];
  const seen = new Set<string>();
  while (queue.length) {
    queue.sort((a, b) => a.cost - b.cost || a.edges.map(e => e.route_id).join('/').localeCompare(b.edges.map(e => e.route_id).join('/')));
    const node = queue.shift()!; if (node.id === to) return node.edges; if (seen.has(node.id)) continue; seen.add(node.id);
    for (const edge of config.routes) {
      if (edge.from_location_id === node.id) queue.push({ id: edge.to_location_id, cost: node.cost + edge.duration_ms, edges: [...node.edges, edge] });
      else if (edge.bidirectional && edge.to_location_id === node.id) queue.push({ id: edge.from_location_id, cost: node.cost + edge.duration_ms, edges: [...node.edges, { ...edge, from_location_id: edge.to_location_id, to_location_id: edge.from_location_id, path: [...edge.path].reverse() }] });
    }
  }
  return [];
}
function advance(r: DemoRun) {
  const now = Date.now();
  if (r.state.status === 'RUNNING' && r.config.schema_version === 2) r.state.sim_time_ms += Math.max(0, now - r.anchor);
  r.anchor = now; r.state.sampled_at = new Date().toISOString();
  if (r.config.schema_version !== 2) return;
  for (const a of r.state.agents) {
    if (a.action) {
      a.position = agentPosition(a, r.state.sim_time_ms);
      if (r.state.status === 'RUNNING' && r.state.sim_time_ms >= a.action.ends_at_ms) {
        const action = a.action;
        a.location_id = action.to_location_id; a.location_name = r.config.locations.find(l => l.location_id === a.location_id)?.name ?? null; a.action = null;
        const schedule = r.config.agents.find(x => x.agent_id === a.agent_id)?.schedule.find(s => !r.completed.includes(s.schedule_id) && s.target_location_id === a.location_id);
        if (schedule) r.completed.push(schedule.schedule_id);
        event(r, 'AgentArrived', `mock-complete-${action.action_id}`, { agent_id: a.agent_id, location_id: a.location_id, action_id: action.action_id });
      }
    }
    const next = [...(r.config.agents.find(x => x.agent_id === a.agent_id)?.schedule ?? [])].filter(s => !r.completed.includes(s.schedule_id)).sort((a, b) => a.at_sim_time_ms - b.at_sim_time_ms || a.schedule_id.localeCompare(b.schedule_id))[0];
    a.current_goal = next?.target_location_id ?? null;
    if (!a.action && next && r.state.status === 'RUNNING' && r.state.sim_time_ms >= next.at_sim_time_ms) {
      if (next.target_location_id === a.location_id) { r.completed.push(next.schedule_id); continue; }
      const edges = pathTo(r.config, a.location_id!, next.target_location_id);
      if (!edges.length) continue;
      a.action = { action_id: crypto.randomUUID(), type: 'MOVE', from_location_id: a.location_id!, to_location_id: next.target_location_id, segments: edges, started_at_ms: r.state.sim_time_ms, ends_at_ms: r.state.sim_time_ms + edges.reduce((n, e) => n + e.duration_ms, 0) };
      a.last_decision = { source: 'rule', action: 'MOVE', target: next.target_location_id, summary: '日程已到时，按固定路线前往目标。', memory_refs: [] };
      event(r, 'DecisionRecorded', `mock-rule-${a.action.action_id}`, { agent_id: a.agent_id, summary: a.last_decision.summary });
      event(r, 'ActionStarted', `mock-rule-${a.action.action_id}`, { agent_id: a.agent_id, action_id: a.action.action_id });
    }
  }
}

export async function mockRequest(path: string, init: RequestInit = {}): Promise<Response> {
  if (init.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
  if (!navigator.onLine) throw new TypeError('Mock 网络离线');
  const url = new URL(path, 'http://mock'); const parts = url.pathname.split('/').filter(Boolean).map(decodeURIComponent); const method = init.method ?? 'GET';
  const body = init.body ? JSON.parse(String(init.body)) : undefined;
  if (path.startsWith('/health')) return response({ status: 'ok', service: 'mock', dependencies: { postgres: 'ok', redis: 'ok' } });
  if (parts[0] === 'templates') return response({ template_id: 'campus-w2', name: campusTemplate.name, config: campusTemplate });
  if (parts[0] === 'experiments') {
    if (method === 'GET') return parts[1] ? database.experiments[parts[1]] ? response(database.experiments[parts[1]]) : response({ detail: '实验不存在' }, 404) : response({ items: Object.values(database.experiments).map(({ config: _config, ...e }) => e).reverse() });
    const id = parts[1] ?? body.experiment_id; const intent = JSON.stringify(body);
    if (method === 'POST' && database.experiments[id]) return database.creationIntents[id] === intent ? response(database.experiments[id]) : response({ detail: '实验 ID 已被不同创建意图使用' }, 409);
    if (method === 'PUT' && !database.experiments[id]) return response({ detail: '实验不存在' }, 404);
    if (!body.name.trim()) return response({ detail: [{ loc: ['body', 'name'], msg: '实验名称不能为空', type: 'value_error' }] }, 422);
    const config: CampusConfig = structuredClone(body.config); config.name = body.name;
    if (method === 'POST') config.agents.forEach((a, i) => { a.agent_id = `${id}-agent-${i + 1}`; a.schedule.forEach((s, j) => { s.schedule_id = `${a.agent_id}-schedule-${j + 1}`; }); });
    database.experiments[id] = { experiment_id: id, name: body.name, config, updated_at: new Date().toISOString() }; if (method === 'POST') database.creationIntents[id] = intent;
    persist(); return response(database.experiments[id], method === 'POST' ? 201 : 200);
  }
  if (parts[0] === 'runs' && !parts[1]) {
    if (method === 'GET') return response({ items: Object.values(database.runs).map(r => ({ run_id: r.state.run_id, experiment_id: r.state.experiment_id, name: r.state.name, status: r.state.status, sim_time_ms: r.state.sim_time_ms, last_seq: r.state.last_seq })).reverse() });
    const previous = database.runs[body.run_id];
    if (previous) return previous.state.experiment_id === body.experiment_id ? response(previous.state) : response({ detail: '运行 ID 冲突' }, 409);
    const exp = database.experiments[body.experiment_id]; if (!exp) return response({ detail: '实验不存在' }, 404);
    const state = fixedSnapshot('DRAFT'); state.run_id = body.run_id; state.experiment_id = exp.experiment_id; state.name = exp.name; state.routes = exp.config.routes; state.locations = exp.config.locations.map(l => ({ ...l, is_open: true }));
    state.agents = exp.config.agents.map(a => ({ agent_id: a.agent_id, name: a.name, location_id: a.initial_location_id, location_name: exp.config.locations.find(l => l.location_id === a.initial_location_id)!.name, position: exp.config.locations.find(l => l.location_id === a.initial_location_id)!.position, action: null }));
    database.runs[state.run_id] = { state, config: structuredClone(exp.config), events: [], receipts: {}, intents: {}, memories: {}, completed: [], anchor: Date.now(), started: false }; persist(); return response(state, 201);
  }
  const r = database.runs[parts[1]]; if (!r) return response({ detail: '运行不存在' }, 404);
  advance(r);
  let result: Response;
  if (parts[2] === 'state') result = response(r.state);
  else if (parts[2] === 'events') { const items = r.events.filter(e => e.seq > Number(url.searchParams.get('after_seq') ?? 0)); const limit = Number(url.searchParams.get('limit') ?? 100); const page = items.slice(0, limit); result = response({ items: page, has_more: items.length > limit, next_seq: page.at(-1)?.seq ?? Number(url.searchParams.get('after_seq') ?? 0) }); }
  else if (parts[2] === 'agents') { const a = r.state.agents.find(a => a.agent_id === parts[3]); result = a ? response({ ...a, memories: r.memories[a.agent_id] ?? [] }) : response({ detail: '角色不存在' }, 404); }
  else if (parts[2] === 'commands' && method === 'GET') result = r.receipts[parts[3]] ? response(r.receipts[parts[3]]) : response({ detail: '命令不存在' }, 404);
  else if (parts[2] === 'commands' && method === 'POST') {
    const request = body as ControlRequest | NoticeRequest; const intent = JSON.stringify(body);
    const old = Object.values(r.receipts).find(c => c.command_id === `mock-${request.request_id}`);
    if (old) return r.intents[request.request_id] === intent ? response(old, 202) : response({ detail: '请求 ID 对应不同内容' }, 409);
    const fault = sessionStorage.getItem('mock-next-fault'); sessionStorage.removeItem('mock-next-fault');
    if (fault === '409') return response({ detail: 'Mock：幂等冲突（用于反馈展示）' }, 409);
    const c: CommandReceipt = { command_id: `mock-${request.request_id}`, status: 'applied', result_event_ids: [], reason: null }; const status = r.state.status;
    const changes = { ValidateConfig: ['DRAFT', 'READY', 'ConfigValidated'], StartRun: ['READY', 'RUNNING', 'RunStarted'], PauseRun: ['RUNNING', 'PAUSED', 'RunPaused'], ResumeRun: ['PAUSED', 'RUNNING', r.started ? 'RunResumed' : 'RunStarted'], StopRun: [['PAUSED', 'RUNNING'], 'FINISHED', 'RunStopped'] } as const;
    const noop = request.type === 'ValidateConfig' && status === 'READY' ? 'already_ready' : ['StartRun', 'ResumeRun'].includes(request.type) && status === 'RUNNING' ? 'already_running' : request.type === 'PauseRun' && status === 'PAUSED' ? 'already_paused' : request.type === 'StopRun' && status === 'FINISHED' ? 'already_finished' : null;
    if (fault === 'rejected') { c.status = 'rejected'; c.reason = 'mock_config_invalid'; }
    else if (fault === 'noop' && request.type !== 'PublishNotice') {
      // Force the authoritative target state too, so a no-op scene stays consistent.
      const targets = { ValidateConfig: 'READY', StartRun: 'RUNNING', ResumeRun: 'RUNNING', PauseRun: 'PAUSED', StopRun: 'FINISHED' } as const;
      r.state.status = targets[request.type];
      c.reason = request.type === 'ValidateConfig' ? 'already_ready' : request.type === 'PauseRun' ? 'already_paused' : request.type === 'StopRun' ? 'already_finished' : 'already_running';
    }
    else if (noop) c.reason = noop;
    else if (request.type === 'PublishNotice' && status === 'RUNNING') {
      const e = event(r, 'NoticePublished', c.command_id, { content: request.payload.content }); c.result_event_ids.push(e.event_id);
      r.state.agents.forEach(a => { (r.memories[a.agent_id] ??= []).unshift({ memory_id: crypto.randomUUID(), source_event_id: e.event_id, content: request.payload.content, sim_time_ms: r.state.sim_time_ms }); });
    } else if (request.type !== 'PublishNotice') {
      const change = changes[request.type]; const origins: readonly string[] = typeof change[0] === 'string' ? [change[0]] : change[0];
      if (origins.includes(status)) {
        r.state.status = change[1]; if (change[1] === 'RUNNING') r.started = true;
        if (change[1] === 'FINISHED') r.state.run_epoch = (r.state.run_epoch ?? 0) + 1;
        c.result_event_ids.push(event(r, change[2], c.command_id, { status: change[1] }).event_id);
        if (change[1] === 'FINISHED') for (const a of r.state.agents) if (a.action) { a.position = agentPosition(a, r.state.sim_time_ms); a.location_id = null; a.location_name = null; a.action = null; event(r, 'ActionInterrupted', c.command_id, { agent_id: a.agent_id, reason: 'run_stopped' }); }
      } else { c.status = 'rejected'; c.reason = 'invalid_run_state'; }
    } else { c.status = 'rejected'; c.reason = 'invalid_run_state'; }
    r.receipts[c.command_id] = c; r.intents[request.request_id] = intent; result = response(c, 202);
    if (fault === 'lost') { persist(); throw new TypeError('Mock：服务端已接收，但响应丢失'); }
  } else result = response({ detail: 'Mock 接口不存在' }, 404);
  persist(); return result;
}
