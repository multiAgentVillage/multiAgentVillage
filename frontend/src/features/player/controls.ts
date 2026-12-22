import type { AgentSummary, RunState } from '../../api/simulation';
import type { WorldObject } from '../world-objects/types';

export interface PlayerView {
  agent_id: string;
  nearby: string[];
  pickup: string[];
  conversation_id: string | null;
  last_speaker_id: string | null;
  locked_until_ms: number | null;
  speaking: boolean;
  ended: boolean;
  busy: boolean;
  message_limit: number;
}

export type Intent =
  | { action: 'MOVE'; target_tile: [number, number] }
  | { action: 'TALK'; target: string; message: string; conversation_id: string | null; end_conversation: boolean }
  | { action: 'WAIT'; duration_ms: number; location_note?: string }
  | { action: 'JOIN_ACTIVITY'; target: string }
  | { action: 'PICK_UP' | 'PLACE'; target: string; object_version: number; hide?: boolean }
  | { action: 'CREATE'; new_object: Pick<WorldObject, 'name' | 'description' | 'visibility' | 'portable'> };

export function tileAt(x: number, y: number, map: { tile_size_px: number; width_tiles: number; height_tiles: number }) {
  const tx = Math.floor(x / map.tile_size_px);
  const ty = Math.floor(y / map.tile_size_px);
  if (!(tx >= 0 && ty >= 0 && tx < map.width_tiles && ty < map.height_tiles)) return null;
  return { x: tx, y: ty };
}

export function playerEnabled(run: Pick<RunState, 'status' | 'player'>, connected: boolean, replay: boolean) {
  return Boolean(run.player && connected && !replay && run.status === 'RUNNING');
}

export function intentBody(run: RunState, request_id: string, intent: Intent) {
  const actor = run.agents.find(a => a.agent_id === run.player?.agent_id && a.tier === 'player');
  if (!actor || run.status !== 'RUNNING') throw new Error('当前无法操作玩家');
  return { request_id, sim_time_ms: run.sim_time_ms, run_epoch: run.run_epoch, plan_version: actor.plan_version, intent };
}

const reasons: Record<string, string> = {
  actor_busy: '请先结束当前动作或交谈', target_busy: '对方正在忙，请稍后再试',
  invalid_target: '无法到达或目标已失效', no_route: '这里没有可走的路线', already_here: '你已经在这里了',
  not_nearby: '请先走近对方，确认你们在同一区域', waiting_for_reply: '正在等对方回复',
  stale_plan: '角色状态已变化，请重试', stale_epoch: '运行状态已变化，请重试',
  stale_object: '物品已被移动', object_out_of_reach: '请走近物品再试', missing_arena: '请进入房间后放置',
  object_limit: '本次运行的物体数量已达上限', stale_conversation: '对话已结束，请重新发起',
  dialogue_turn_limit: '本次交谈已结束', invalid_message: '请检查消息长度',
};
export function rejection(reason: string | null) {
  return reason && Object.hasOwn(reasons, reason) ? reasons[reason] : '操作未执行，请确认当前状态';
}

/** Hosted events use designated audience spots, not every tile in the arena. */
export function joinableActivities(run: RunState, me: AgentSummary) {
  if (me.action || me.chatting_with || me.is_sleeping) return [];
  return (run.activities ?? []).filter(activity => {
    if (me.activity_id === activity.activity_id || activity.status === 'cancelled' || activity.status === 'finished'
        || run.sim_time_ms < activity.starts_at_ms || run.sim_time_ms >= activity.ends_at_ms) return false;
    const main = run.locations.find(loc => loc.location_id === activity.location_id);
    if (!main?.is_open) return false;
    if (!activity.activity_type) {
      return main.location_id === me.location_id || (me.arena_id && main.arena_id === me.arena_id);
    }
    if (activity.status !== (activity.activity_type === 'hosted' ? 'active' : 'open')) return false;
    const places = activity.participant_location_ids?.length ? activity.participant_location_ids : [main.location_id];
    return !!me.location_id && places.includes(me.location_id)
      && run.locations.some(loc => loc.location_id === me.location_id && loc.is_open);
  });
}
