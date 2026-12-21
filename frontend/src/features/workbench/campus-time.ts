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

export function campusStamp(clock: CampusClock, ms: number) {
  const d = new Date(epoch(clock.start_at) + Math.floor(ms * clock.time_multiplier));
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
