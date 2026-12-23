import type { ResolvedAgentPose, SpeechBubbleModel } from './types.ts';

const ACTIVITY_BADGE_MAX_UNITS = 10;
export const TOOLTIP_FLIP_TOP_THRESHOLD_PX = 96;
const DISPLAY_EMOJI_RE =
  /(?:[\u{1F1E6}-\u{1F1FF}]{2}|\p{Extended_Pictographic}(?:\uFE0F|\p{Emoji_Modifier})?(?:\u200D\p{Extended_Pictographic}(?:\uFE0F|\p{Emoji_Modifier})?)*)/u;

/**
 * Extracts at most one valid pictographic emoji cluster for overhead badges and speech bubbles.
 * Strips prose/dialogue text (including from historical archived runs) while preserving '◈'.
 */
export function sanitizeDisplayEmoji(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed === '◈') return '◈';
  const match = DISPLAY_EMOJI_RE.exec(trimmed);
  return match ? match[0] : null;
}

export function resolveTooltipPlacement(screenY: number): 'top' | 'bottom' {
  return screenY < TOOLTIP_FLIP_TOP_THRESHOLD_PX ? 'bottom' : 'top';
}

/**
 * Formats an activity description into a compact plain-text pill when no emoji is provided.
 * Strictly manipulates plain text (never parses or constructs HTML).
 */
export function formatCompactActivityBadge(description: string | null | undefined): string {
  if (!description) return '';
  const cleaned = description.replace(/\s+/g, ' ').trim();
  if (!cleaned) return '';

  let units = 0;
  let result = '';
  for (const ch of cleaned) {
    const weight = ch.charCodeAt(0) > 255 ? 2 : 1;
    if (units + weight > ACTIVITY_BADGE_MAX_UNITS) {
      return `${result}…`;
    }
    result += ch;
    units += weight;
  }
  return result;
}

/**
 * Computes a deterministic signature for discrete HTML/DOM overlay content changes.
 * Includes `activityDescription` so updates without an emoji change still trigger re-sync.
 */
export function buildOverlayContentSignature(
  poses: readonly Pick<ResolvedAgentPose, 'agentId' | 'name' | 'emoji' | 'activityDescription' | 'selected' | 'spriteKey'>[],
  bubbles: readonly Pick<SpeechBubbleModel, 'id' | 'text' | 'emoji'>[],
  labelSig: string,
): string {
  return [
    poses
      .map((p) => `${p.agentId}|${p.name}|${p.emoji ?? ''}|${p.activityDescription ?? ''}|${p.selected ? 1 : 0}|${p.spriteKey}`)
      .join(';'),
    bubbles.map((b) => `${b.id}|${b.text}|${b.emoji ?? ''}`).join(';'),
    labelSig,
  ].join('::');
}
