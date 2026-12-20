import type { CampusClock } from '../../api/simulation.ts';
import type { ActivityConfig } from '../../api/experiments.ts';

// UTC arithmetic represents naive campus dates without browser timezone or DST shifts.
const epoch = (value: string) => Date.parse(value + ':00Z');

export function campusTime(clock: CampusClock, ms: number) {
  return new Date(epoch(clock.start_at) + Math.floor(ms * clock.time_multiplier)).toISOString().slice(0, 16);
}

export function simulationTime(clock: CampusClock, stamp: string) {
  return Math.ceil((epoch(stamp) - epoch(clock.start_at)) / clock.time_multiplier);
}

const windows: Record<string, [string, string]> = {
  'tsinghua-lecture': ['09:00', '10:30'],
  'xuetang-ai-seminar': ['14:00', '15:30'],
  'zijing-coffee-chat': ['16:00', '17:00'],
  'lotus-poetry-salon': ['19:00', '20:30'],
};

function presetWindow(clock: CampusClock, id: string) {
  if (!windows[id]) return null;
  const [start, end] = windows[id];
  const date = clock.start_at.slice(0, 10);
  const offset = start < clock.start_at.slice(11) ? 86400000 : 0;
  const at = (time: string) => Math.ceil((epoch(date + 'T' + time) + offset - epoch(clock.start_at)) / clock.time_multiplier);
  return { starts_at_ms: at(start), ends_at_ms: at(end) };
}

export function retimeActivity(item: ActivityConfig, old: CampusClock, next: CampusClock) {
  const prev = presetWindow(old, item.activity_id);
  if (prev && prev.starts_at_ms === item.starts_at_ms && prev.ends_at_ms === item.ends_at_ms) {
    return { ...item, ...presetWindow(next, item.activity_id) };
  }
  return {
    ...item,
    starts_at_ms: simulationTime(next, campusTime(old, item.starts_at_ms)),
    ends_at_ms: simulationTime(next, campusTime(old, item.ends_at_ms)),
  };
}
