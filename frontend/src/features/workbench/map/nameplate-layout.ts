export const COMPACT_ZOOM_THRESHOLD = 0.6;
const NAMEPLATE_GAP_PX = 4;
const VIEWPORT_MARGIN_PX = 4;

export interface NameplateRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface NameplateLayoutInput {
  agentId: string;
  anchorX: number;
  anchorY: number;
  width: number;
  height: number;
  selected: boolean;
  compact: boolean;
  hasOverheadBadge: boolean;
  priority?: number;
}

export interface NameplateLayoutPlacement {
  agentId: string;
  offsetX: number;
  offsetY: number;
  shifted: boolean;
  rect: NameplateRect;
}

/**
 * Estimates a conservative bounding box for a character nameplate at compact or normal zoom.
 */
export function estimateNameplateBox(name: string, compact: boolean): { width: number; height: number } {
  let units = 0;
  for (const ch of name) {
    units += ch.charCodeAt(0) > 255 ? 1.8 : 1;
  }
  if (compact) {
    return {
      width: Math.round(Math.max(32, Math.min(92, units * 6.4 + 12))),
      height: 18,
    };
  }
  return {
    width: Math.round(Math.max(40, Math.min(112, units * 7.2 + 18))),
    height: 23,
  };
}

/**
 * Estimates the screen-space bounding box of an arena landmark label used as a soft obstacle.
 */
export function estimateArenaLabelBox(text: string, compact: boolean): { width: number; height: number } {
  let units = 0;
  for (const ch of text) {
    units += ch.charCodeAt(0) > 255 ? 1.85 : 1;
  }
  if (compact) {
    return {
      width: Math.round(Math.max(48, units * 6.0 + 16)),
      height: 20,
    };
  }
  return {
    width: Math.round(Math.max(56, units * 6.8 + 18)),
    height: 24,
  };
}

function rectsOverlap(a: NameplateRect, b: NameplateRect, gap: number): boolean {
  return !(
    a.x + a.width + gap <= b.x
    || b.x + b.width + gap <= a.x
    || a.y + a.height + gap <= b.y
    || b.y + b.height + gap <= a.y
  );
}

function clampToViewport(rect: NameplateRect, viewport: { width: number; height: number }): NameplateRect {
  const maxX = Math.max(VIEWPORT_MARGIN_PX, viewport.width - rect.width - VIEWPORT_MARGIN_PX);
  const maxY = Math.max(VIEWPORT_MARGIN_PX, viewport.height - rect.height - VIEWPORT_MARGIN_PX);
  return {
    ...rect,
    x: Math.max(VIEWPORT_MARGIN_PX, Math.min(maxX, rect.x)),
    y: Math.max(VIEWPORT_MARGIN_PX, Math.min(maxY, rect.y)),
  };
}

/**
 * Deterministic lightweight screen-space nameplate avoidance.
 * - Selected agent claims its default bottom-center slot first; remaining agents sort stably by `agentId`.
 * - Hard constraint: zero overlap between placed nameplates.
 * - Soft preference: avoid overlapping visible arena landmark labels when a close slot is free.
 * - Same inputs always produce identical offsets (zero jitter when paused or disconnected).
 */
export function resolveNameplateLayout(
  items: readonly NameplateLayoutInput[],
  viewport: { width: number; height: number },
  obstacles: readonly NameplateRect[] = [],
): NameplateLayoutPlacement[] {
  const ordered = [...items].sort((a, b) =>
    ((b.selected ? 1 : 0) - (a.selected ? 1 : 0))
    || ((b.priority ?? 0) - (a.priority ?? 0))
    || a.agentId.localeCompare(b.agentId),
  );

  const placed: NameplateRect[] = [];
  const placements: NameplateLayoutPlacement[] = [];

  for (const item of ordered) {
    const baseTop = item.compact ? 6 : 8;
    const idealX = item.anchorX - item.width / 2;
    const idealY = item.anchorY + baseTop;
    const stepX = item.width + NAMEPLATE_GAP_PX;
    const halfX = Math.round(item.width * 0.58 + NAMEPLATE_GAP_PX);
    const stepY = item.height + NAMEPLATE_GAP_PX;
    const headClear = item.compact ? 14 : 22;
    const badgeExtra = item.hasOverheadBadge ? (item.compact ? 18 : 24) : 0;
    const aboveY = -(baseTop + headClear + badgeExtra + item.height);

    const candidateOffsets: ReadonlyArray<[number, number]> = [
      [0, 0],
      [0, stepY],
      [halfX, 0],
      [-halfX, 0],
      [stepX, 0],
      [-stepX, 0],
      [0, aboveY],
      [halfX, -Math.round(item.height * 0.75)],
      [-halfX, -Math.round(item.height * 0.75)],
      [halfX, stepY],
      [-halfX, stepY],
      [stepX, stepY],
      [-stepX, stepY],
      [halfX, aboveY],
      [-halfX, aboveY],
      [0, stepY * 2],
      [stepX, aboveY],
      [-stepX, aboveY],
      [0, stepY * 3],
      [Math.round(stepX * 1.6), 0],
      [-Math.round(stepX * 1.6), 0],
      [Math.round(stepX * 1.6), stepY],
      [-Math.round(stepX * 1.6), stepY],
    ];

    let bestNoObstacle: NameplateRect | undefined;
    let firstFree: NameplateRect | undefined;

    for (const [ox, oy] of candidateOffsets) {
      const candidate = clampToViewport(
        { x: idealX + ox, y: idealY + oy, width: item.width, height: item.height },
        viewport,
      );
      if (placed.some((existing) => rectsOverlap(candidate, existing, NAMEPLATE_GAP_PX))) {
        continue;
      }
      if (!firstFree) {
        firstFree = candidate;
      }
      if (!obstacles.some((obs) => rectsOverlap(candidate, obs, 2))) {
        bestNoObstacle = candidate;
        break;
      }
    }

    let chosen = bestNoObstacle ?? firstFree;

    if (!chosen) {
      // Deterministic expanding ring fallback so crowded groups (e.g. 25 agents) still never overlap.
      let bestDist = Number.POSITIVE_INFINITY;
      for (let ring = 1; ring <= 6 && !chosen; ring += 1) {
        for (let gy = -ring; gy <= ring; gy += 1) {
          for (let gx = -ring; gx <= ring; gx += 1) {
            if (Math.abs(gx) !== ring && Math.abs(gy) !== ring) continue;
            const candidate = clampToViewport(
              {
                x: idealX + gx * stepX,
                y: idealY + gy * stepY,
                width: item.width,
                height: item.height,
              },
              viewport,
            );
            if (placed.some((existing) => rectsOverlap(candidate, existing, NAMEPLATE_GAP_PX))) {
              continue;
            }
            const dist = Math.hypot(candidate.x - idealX, candidate.y - idealY);
            if (dist < bestDist) {
              bestDist = dist;
              chosen = candidate;
            }
          }
        }
      }
    }

    const finalRect = chosen ?? clampToViewport(
      { x: idealX, y: idealY, width: item.width, height: item.height },
      viewport,
    );

    const offsetX = Math.round(finalRect.x - idealX);
    const offsetY = Math.round(finalRect.y - idealY);

    placed.push(finalRect);
    placements.push({
      agentId: item.agentId,
      offsetX,
      offsetY,
      shifted: Math.abs(offsetX) > 2 || Math.abs(offsetY) > 2,
      rect: finalRect,
    });
  }

  return placements;
}
