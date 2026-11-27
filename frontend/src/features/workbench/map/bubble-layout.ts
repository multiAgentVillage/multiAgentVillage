export interface BubbleLayoutInput {
  id: string;
  agentId: string;
  anchorX: number;
  anchorY: number;
  width: number;
  height: number;
  priority: number;
  startedAtMs: number;
}

export interface BubbleLayoutPlacement {
  id: string;
  agentId: string;
  x: number;
  y: number;
  width: number;
  height: number;
  tailSide: 'bottom' | 'left' | 'right';
}

interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

const HEAD_CLEARANCE_PX = 42;
const VIEWPORT_MARGIN_PX = 8;
const BUBBLE_GAP_PX = 8;

/**
 * Deterministic visual size estimate for a pixel-art Chinese/ASCII speech bubble.
 */
export function estimateBubbleBox(text: string, speakerName: string): { width: number; height: number } {
  let visualUnits = 0;
  for (const ch of text) {
    visualUnits += ch.charCodeAt(0) > 255 ? 1.85 : 1;
  }
  const speakerUnits = [...speakerName].reduce((sum, ch) => sum + (ch.charCodeAt(0) > 255 ? 1.85 : 1), 0);
  const contentWidth = Math.max(visualUnits * 7.4 + 26, speakerUnits * 7 + 44);
  const width = Math.round(Math.max(132, Math.min(228, contentWidth)));
  const charsPerLine = Math.max(12, Math.floor((width - 24) / 7.2));
  const lines = Math.min(4, Math.max(1, Math.ceil(visualUnits / charsPerLine)));
  const height = Math.round(34 + lines * 18);
  return { width, height };
}

function overlaps(a: Rect, b: Rect, gap: number): boolean {
  return !(
    a.x + a.width + gap <= b.x
    || b.x + b.width + gap <= a.x
    || a.y + a.height + gap <= b.y
    || b.y + b.height + gap <= a.y
  );
}

function clampRect(rect: Rect, viewport: { width: number; height: number }): Rect {
  const maxX = Math.max(VIEWPORT_MARGIN_PX, viewport.width - rect.width - VIEWPORT_MARGIN_PX);
  const maxY = Math.max(VIEWPORT_MARGIN_PX, viewport.height - rect.height - VIEWPORT_MARGIN_PX);
  return {
    ...rect,
    x: Math.max(VIEWPORT_MARGIN_PX, Math.min(maxX, rect.x)),
    y: Math.max(VIEWPORT_MARGIN_PX, Math.min(maxY, rect.y)),
  };
}

function computeTailSide(rect: Rect, anchorX: number): 'bottom' | 'left' | 'right' {
  const centerX = rect.x + rect.width / 2;
  const dx = centerX - anchorX;
  if (dx > rect.width * 0.42) return 'left';
  if (dx < -rect.width * 0.42) return 'right';
  return 'bottom';
}

/**
 * Deterministic screen-space collision avoidance for concurrent speech bubbles.
 * Higher priority (selected speaker, then newest message) claims ideal anchor slots first.
 */
export function resolveBubbleLayout(
  items: readonly BubbleLayoutInput[],
  viewport: { width: number; height: number },
): BubbleLayoutPlacement[] {
  const ordered = [...items].sort((a, b) =>
    (b.priority - a.priority)
    || (b.startedAtMs - a.startedAtMs)
    || a.id.localeCompare(b.id),
  );

  const placed: Rect[] = [];
  const placements: BubbleLayoutPlacement[] = [];

  for (const item of ordered) {
    const idealX = item.anchorX - item.width / 2;
    const idealY = item.anchorY - HEAD_CLEARANCE_PX - item.height;
    const stepX = item.width + BUBBLE_GAP_PX;
    const halfX = Math.round(stepX * 0.55);
    const stepY = item.height + BUBBLE_GAP_PX;

    // Candidate offsets ordered by visual proximity to the speaker's head.
    const candidateOffsets: ReadonlyArray<[number, number]> = [
      [0, 0],
      [0, -stepY],
      [-stepX, 0],
      [stepX, 0],
      [-halfX, -stepY],
      [halfX, -stepY],
      [-stepX, -stepY],
      [stepX, -stepY],
      [0, -stepY * 2],
      [-stepX, -stepY * 2],
      [stepX, -stepY * 2],
      [0, stepY],
      [-stepX, stepY],
      [stepX, stepY],
      [-stepX * 2, 0],
      [stepX * 2, 0],
      [-stepX * 2, -stepY],
      [stepX * 2, -stepY],
    ];

    let chosen: Rect | undefined;
    for (const [ox, oy] of candidateOffsets) {
      const candidate = clampRect(
        { x: idealX + ox, y: idealY + oy, width: item.width, height: item.height },
        viewport,
      );
      if (!placed.some((existing) => overlaps(candidate, existing, BUBBLE_GAP_PX))) {
        chosen = candidate;
        break;
      }
    }

    if (!chosen) {
      // Systematic scan across the viewport grid as guaranteed fallback.
      const cols = Math.max(1, Math.floor((viewport.width - VIEWPORT_MARGIN_PX * 2) / stepX) + 1);
      const rows = Math.max(1, Math.floor((viewport.height - VIEWPORT_MARGIN_PX * 2) / stepY) + 1);
      let bestDist = Number.POSITIVE_INFINITY;
      for (let r = 0; r < rows; r += 1) {
        for (let c = 0; c < cols; c += 1) {
          const candidate = clampRect(
            {
              x: VIEWPORT_MARGIN_PX + c * stepX,
              y: VIEWPORT_MARGIN_PX + r * stepY,
              width: item.width,
              height: item.height,
            },
            viewport,
          );
          if (placed.some((existing) => overlaps(candidate, existing, BUBBLE_GAP_PX))) continue;
          const dist = Math.hypot(candidate.x - idealX, candidate.y - idealY);
          if (dist < bestDist) {
            bestDist = dist;
            chosen = candidate;
          }
        }
      }
    }

    const finalRect = chosen ?? clampRect(
      { x: idealX, y: idealY, width: item.width, height: item.height },
      viewport,
    );

    placed.push(finalRect);
    placements.push({
      id: item.id,
      agentId: item.agentId,
      x: Math.round(finalRect.x),
      y: Math.round(finalRect.y),
      width: finalRect.width,
      height: finalRect.height,
      tailSide: computeTailSide(finalRect, item.anchorX),
    });
  }

  return placements;
}
