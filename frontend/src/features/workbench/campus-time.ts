import type { CampusClock } from '../../api/simulation.ts';
import type { ActivityConfig } from '../../api/experiments.ts';

// UTC arithmetic represents naive campus dates without browser timezone or DST shifts.
const epoch = (value: string) => Date.parse(value + ':00Z');

function safeCampusDate(clock: CampusClock, ms: number): Date {
  const base = epoch(clock.start_at);
  const safeBase = Number.isFinite(base) ? base : 0;
  const safeMs = Number.isFinite(ms) ? ms : 0;
  const mult = Number.isFinite(clock.time_multiplier) ? clock.time_multiplier : 1;
  const target = safeBase + Math.floor(safeMs * mult);
  const date = new Date(Number.isFinite(target) ? target : safeBase);
  return Number.isNaN(date.getTime()) ? new Date(0) : date;
}

export function campusTime(clock: CampusClock, ms: number) {
  return safeCampusDate(clock, ms).toISOString().slice(0, 16);
}

export function simulationTime(clock: CampusClock, stamp: string) {
  return Math.ceil((epoch(stamp) - epoch(clock.start_at)) / clock.time_multiplier);
}

export function campusStamp(clock: CampusClock, ms: number) {
  const d = safeCampusDate(clock, ms);
  const iso = d.toISOString();
  return `${iso.slice(0, 10)} 星期${'日一二三四五六'[d.getUTCDay()]} ${iso.slice(11, 19)}`;
}

export function retimeActivity(item: ActivityConfig, old: CampusClock, next: CampusClock, template = true) {
  const start = epoch(campusTime(old, item.starts_at_ms));
  const end = epoch(campusTime(old, item.ends_at_ms));
  const origin = epoch(next.start_at);
  // A fresh template may move to another date. Saved experiments keep absolute dates.
  const day = 86400000;
  const shift = template && start < origin ? Math.ceil((origin - start) / day) * day : 0;
  return {
    ...item,
    starts_at_ms: Math.ceil((start + shift - origin) / next.time_multiplier),
    ends_at_ms: Math.ceil((end + shift - origin) / next.time_multiplier),
  };
}
