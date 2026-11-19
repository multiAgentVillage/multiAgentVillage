import type { CampusConfig, RunState, RunStatus } from '../api/simulation.ts';
import { agentPosition } from '../features/workbench/motion.ts';

const locations: CampusConfig['locations'] = [
  { location_id: 'dormitory', name: '宿舍', position: { x: 100, y: 300 }, capacity: null },
  { location_id: 'teaching-building', name: '教学楼', position: { x: 100, y: 100 }, capacity: null },
  { location_id: 'library', name: '图书馆', position: { x: 350, y: 100 }, capacity: null },
  { location_id: 'cafeteria', name: '食堂', position: { x: 350, y: 300 }, capacity: null },
  { location_id: 'activity-room', name: '活动室', position: { x: 600, y: 100 }, capacity: null },
];
const edgeData: [string, string, string, number][] = [
  ['dorm-teaching', 'dormitory', 'teaching-building', 8000], ['teaching-library', 'teaching-building', 'library', 8000],
  ['library-cafeteria', 'library', 'cafeteria', 8000], ['cafeteria-dorm', 'cafeteria', 'dormitory', 8000],
  ['teaching-activity', 'teaching-building', 'activity-room', 10000], ['activity-cafeteria', 'activity-room', 'cafeteria', 12000],
];
export const campusTemplate: CampusConfig = {
  schema_version: 2, name: '校园日常 · 规则实验', seed: 7, locations,
  routes: edgeData.map(([route_id, from_location_id, to_location_id, duration_ms]) => ({ route_id, from_location_id, to_location_id, duration_ms, bidirectional: true,
    path: route_id === 'teaching-activity' ? [{ x: 100, y: 100 }, { x: 350, y: 60 }, { x: 600, y: 100 }] : [locations.find(l => l.location_id === from_location_id)!.position, locations.find(l => l.location_id === to_location_id)!.position] })),
  agents: [
    ['chen-yu', '陈宇', 'teaching-building', 5000, 'activity-room'], ['lin-xia', '林夏', 'library'], ['zhou-ning', '周宁', 'activity-room'],
    ['li-mu', '李沐', 'cafeteria', 10000, 'library'], ['wang-yue', '王悦', 'dormitory', 0, 'cafeteria'],
    ['zhao-hang', '赵航', 'teaching-building', 20000, 'library'], ['sun-ke', '孙可', 'library'], ['xu-an', '许安', 'activity-room', 15000, 'dormitory'],
  ].map(([id, name, start, time, target]) => ({ agent_id: String(id), name: String(name), biography: `${name}是一位参与校园日常活动的同学。`, interests: ['阅读', '校园生活'], goals: ['完成日程'], initial_location_id: String(start),
    schedule: time === undefined ? [] : [{ schedule_id: `${id}-1`, at_sim_time_ms: Number(time), target_location_id: String(target) }] })),
  activities: [{ activity_id: 'reading-club', name: '社团读书会', location_id: 'activity-room', starts_at_ms: 60000, ends_at_ms: 120000 }],
};

export function fixedSnapshot(status: RunStatus): RunState {
  const moving = ['RUNNING', 'PAUSED', 'FINISHED'].includes(status);
  const run: RunState = {
    run_id: `demo-${status.toLowerCase()}`, experiment_id: 'demo-experiment', name: `校园规则演示 · ${status}`, status,
    sim_time_ms: moving ? 9000 : 0, last_seq: 0, run_epoch: status === 'FINISHED' ? 1 : 0, sim_speed: 1,
    sampled_at: new Date().toISOString(), recovery_reason: null,
    locations: locations.map(l => ({ ...l, is_open: true })), routes: campusTemplate.routes,
    rule_status: { mode: 'rule', status: 'ok', failed_jobs: 0, message: 'Mock 固定场景，不代表后端已实现。' },
    agents: campusTemplate.agents.map(a => ({ agent_id: a.agent_id, name: a.name, location_id: a.initial_location_id,
      location_name: locations.find(l => l.location_id === a.initial_location_id)!.name,
      position: locations.find(l => l.location_id === a.initial_location_id)!.position,
      current_goal: a.schedule[0]?.target_location_id ?? null, action: null, plan_version: 0,
      last_decision: null, decision_status: { status: 'idle', source: 'rule', summary: null, error_code: null } })),
  };
  if (moving) {
    const chen = run.agents[0];
    chen.action = { action_id: 'fixed-chen-move', type: 'MOVE', from_location_id: 'teaching-building', to_location_id: 'activity-room', segments: [campusTemplate.routes[4]], started_at_ms: 5000, ends_at_ms: 15000 };
    chen.position = agentPosition(chen, 9000);
    if (status === 'FINISHED') { chen.action = null; chen.location_id = null; chen.location_name = null; }
  }
  return structuredClone(run);
}
