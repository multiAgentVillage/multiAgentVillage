import { useImperativeHandle, useLayoutEffect, useRef } from 'react';
import type { Ref } from 'react';
import { resolveSpriteSheetSpec } from './asset-registry';
import type { OverlayContentSnapshot } from './CampusPhaserScene';
import { COMPACT_ZOOM_THRESHOLD } from './nameplate-layout';
import { formatCompactActivityBadge, resolveTooltipPlacement, sanitizeDisplayEmoji } from './overlay-helpers';
import type { ProjectedOverlayFrame } from './types';

export interface MapOverlayHandle {
  applyFrame: (frame: ProjectedOverlayFrame) => void;
}

interface MapOverlayLayerProps {
  ref?: Ref<MapOverlayHandle>;
  content: OverlayContentSnapshot;
  onSelectAgent: (agentId: string) => void;
  onFollow:(id:string)=>void;
  onGroup?:(ids:string[])=>void;
  onSpeech?:(id:string)=>void;
  onContainerMetrics?: (simTimeMs: number, frozen: boolean, zoom: number) => void;
}

/**
 * Full HTML/DOM pixel-art overlay synced on the exact same animation frame as Phaser.
 * All text (dialogue bubbles, emojis, activity tooltips, nameplates, area tags) is rendered strictly as React plain text.
 */
export function MapOverlayLayer({
  ref,
  content,
  onSelectAgent,onFollow,onGroup,onSpeech,
  onContainerMetrics,
}: MapOverlayLayerProps) {
  const overlayRootRef = useRef<HTMLDivElement | null>(null);
  const agentNodes = useRef(new Map<string, HTMLDivElement>());
  const badgeNodes = useRef(new Map<string, HTMLSpanElement>());
  const nameplateNodes = useRef(new Map<string, HTMLButtonElement>());
  const bubbleNodes = useRef(new Map<string, HTMLDivElement>());
  const labelNodes = useRef(new Map<string, HTMLDivElement>());
  const latestFrameRef = useRef<ProjectedOverlayFrame | null>(null);
  const metricsRef = useRef(onContainerMetrics);
  metricsRef.current = onContainerMetrics;

  const paintFrame = (frame: ProjectedOverlayFrame) => {
    latestFrameRef.current = frame;
    metricsRef.current?.(frame.displayTimeMs, frame.frozen, frame.zoom);

    const root = overlayRootRef.current;
    if (root) {
      const nextTier = frame.zoom < COMPACT_ZOOM_THRESHOLD ? 'compact' : 'normal';
      if (root.dataset.zoomTier !== nextTier) {
        root.dataset.zoomTier = nextTier;
      }
    }

    const agentMap = new Map(frame.agents.map((a) => [a.agentId, a]));
    for (const [agentId, el] of agentNodes.current.entries()) {
      const proj = agentMap.get(agentId);
      if (!proj || !proj.visible) {
        el.style.visibility = 'hidden';
        continue;
      }
      el.style.visibility = 'visible';
      // Outer anchor stays locked to authoritative world projection (never shifted by nameplate avoidance).
      el.style.transform = `translate3d(${proj.screenX.toFixed(1)}px, ${proj.screenY.toFixed(1)}px, 0)`;
      el.dataset.x = proj.worldX.toFixed(1);
      el.dataset.y = proj.worldY.toFixed(1);
      el.dataset.direction = proj.direction;
      el.dataset.phase = proj.phase;
      el.dataset.actionId = proj.actionId ?? '';
      el.dataset.spriteKey = proj.spriteKey;
      el.dataset.tooltipPlacement = resolveTooltipPlacement(proj.screenY);
      el.style.setProperty('--badge-min-top', `${Math.ceil(3 - proj.screenY)}px`);
      if (proj.sharedCount){
        const count=String(proj.sharedCount);
        if(el.dataset.sharedCount!==count){
          el.dataset.sharedCount=count;
          el.querySelector('.occupants')!.textContent=count;
        }
      }
      else if (el.hasAttribute('data-shared-count')) delete el.dataset.sharedCount;

      const badge = badgeNodes.current.get(agentId);
      if (badge) {
        badge.style.visibility = proj.badgeVisible ? 'inherit' : 'hidden';
        badge.style.pointerEvents = proj.badgeVisible ? '' : 'none';
      }

      const nameplate = nameplateNodes.current.get(agentId);
      if (nameplate) {
        nameplate.style.visibility = proj.nameplateVisible ? 'inherit' : 'hidden';
        nameplate.style.transform = `translate3d(${proj.nameplateOffsetX}px, ${proj.nameplateOffsetY}px, 0)`;
        nameplate.dataset.shifted = String(proj.nameplateShifted);
      }
    }

    const bubbleMap = new Map(frame.bubbles.map((b) => [b.id, b]));
    for (const [bubbleId, el] of bubbleNodes.current.entries()) {
      const proj = bubbleMap.get(bubbleId);
      if (!proj || !proj.visible) {
        el.style.visibility = 'hidden';
        continue;
      }
      el.style.visibility = 'visible';
      el.style.transform = `translate3d(${proj.screenX}px, ${proj.screenY}px, 0)`;
      el.style.width = `${proj.width}px`;
      el.style.opacity = proj.opacity.toFixed(3);
      el.dataset.frozen = String(frame.frozen);
      el.dataset.tail = proj.tailSide;
    }

    const labelMap = new Map(frame.labels.map((l) => [l.id, l]));
    for (const [labelId, el] of labelNodes.current.entries()) {
      const proj = labelMap.get(labelId);
      if (!proj || !proj.visible) {
        el.style.visibility = 'hidden';
        continue;
      }
      el.style.visibility = 'visible';
      el.style.transform = `translate3d(${proj.screenX.toFixed(1)}px, ${proj.screenY.toFixed(1)}px, 0)`;
    }
  };

  useImperativeHandle(ref, () => ({
    applyFrame: paintFrame,
  }), []);

  // Re-apply latest camera projection immediately after React commits any new/updated DOM nodes
  // so newly spawned bubbles, badges, or labels never flash at (0, 0).
  useLayoutEffect(() => {
    if (latestFrameRef.current) {
      paintFrame(latestFrameRef.current);
    }
  }, [content]);

  const spriteFrameHeight = resolveSpriteSheetSpec('default').frameHeight;

  return (
    <div
      ref={overlayRootRef}
      className="map-dom-overlay"
      data-zoom-tier="normal"
      data-sprite-height={String(spriteFrameHeight)}
      aria-live="polite"
    >
      {/* Area & spot labels */}
      <div className="map-overlay-labels">
        {content.labels.map((label) => (
          <div
            key={label.id}
            ref={(el) => {
              if (el) labelNodes.current.set(label.id, el);
              else labelNodes.current.delete(label.id);
            }}
            className={`pixel-map-label is-${label.kind}${label.isOpen ? '' : ' is-closed'}`}
            style={{ visibility: 'hidden' }}
          >
            <span>{label.text}</span>
            {label.noteCount > 0 && <span className="pixel-label-note">{label.noteCount}</span>}
          </div>
        ))}
      </div>

      {/* Character nameplates, overhead emojis/activities, and semantic verification anchors */}
      <div className="map-overlay-agents">
        {content.agents.map((agent) => {
          const displayEmoji = sanitizeDisplayEmoji(agent.emoji);
          const hasEmoji = Boolean(displayEmoji);
          const hasActivity = Boolean(agent.activityDescription);
          const compactActivity = !hasEmoji && hasActivity
            ? formatCompactActivityBadge(agent.activityDescription)
            : '';

          return (
            <div
              key={agent.agentId}
              ref={(el) => {
                if (el) agentNodes.current.set(agent.agentId, el);
                else agentNodes.current.delete(agent.agentId);
              }}
              className={`pixel-agent-anchor${agent.selected ? ' is-selected' : ''}`}
              data-testid={`map-agent-${agent.agentId}`}
              data-sprite-key={agent.spriteKey}
              style={{ visibility: 'hidden' }}
            >
              <button className="occupants" aria-label="查看重叠人物" onClick={()=>{
                const all=latestFrameRef.current?.agents??[];
                const at=all.find(p=>p.agentId===agent.agentId);
                if(at)onGroup?.(all.filter(p=>p.worldX===at.worldX&&p.worldY===at.worldY&&p.phase!=='moving').map(p=>p.agentId));
              }}/>
              {(hasEmoji || hasActivity) && (
                <span
                  ref={(el) => {
                    if (el) badgeNodes.current.set(agent.agentId, el);
                    else badgeNodes.current.delete(agent.agentId);
                  }}
                  className={`pixel-emoji-badge${hasEmoji ? '' : ' is-activity-only'}${hasActivity ? ' has-tooltip' : ''}`}
                  data-testid={hasEmoji ? `agent-emoji-${agent.agentId}` : `agent-activity-${agent.agentId}`}
                  data-activity-description={agent.activityDescription ?? ''}
                  title={agent.activityDescription ?? undefined}
                  tabIndex={hasActivity ? 0 : undefined}
                >
                  <span className="pixel-badge-glyph">{hasEmoji ? displayEmoji : compactActivity}</span>
                  {hasActivity && (
                    <span
                      className="pixel-activity-tooltip"
                      role="tooltip"
                      data-testid={`agent-tooltip-${agent.agentId}`}
                    >
                      {agent.activityDescription}
                    </span>
                  )}
                </span>
              )}
              <button
                ref={(el) => {
                  if (el) nameplateNodes.current.set(agent.agentId, el);
                  else nameplateNodes.current.delete(agent.agentId);
                }}
                type="button"
                className={`pixel-nameplate${agent.selected ? ' is-selected' : ''}${agent.tier !== 'background' ? ' is-core' : ' is-background'}`}
                data-tier={agent.tier}
                aria-label={`定位${agent.name}`}
                aria-pressed={agent.selected}
                onClick={() => onSelectAgent(agent.agentId)} onDoubleClick={()=>onFollow(agent.agentId)}
              >
                {agent.tier === 'player' && '我 · '}{agent.name}
              </button>
            </div>
          );
        })}
      </div>

      {/* Pixel-art speech bubbles (plain text only, anti-XSS, anti-overlap) */}
      <div className="map-overlay-bubbles">
        {content.bubbles.map((bubble) => (
          <div
            key={bubble.id}
            ref={(el) => {
              if (el) bubbleNodes.current.set(bubble.id, el);
              else bubbleNodes.current.delete(bubble.id);
            }}
            className={`pixel-bubble${bubble.isPreview ? ' is-preview' : ''}${bubble.compactIcon ? ' is-icon' : ''}`}
            data-testid={`speech-bubble-${bubble.agentId}`}
            role="button" tabIndex={0} onClick={()=>onSpeech?.(bubble.eventId)}
            onKeyDown={e=>{if(e.key==='Enter')onSpeech?.(bubble.eventId)}}
            title={bubble.compactIcon ? `${bubble.speakerName}：${bubble.fullText ?? bubble.text}` : undefined}
            data-event-id={bubble.eventId}
            data-sim-time-ms={Math.floor(bubble.startedAtMs)}
            data-preview={String(bubble.isPreview)}
            data-tail="bottom"
            style={{ visibility: 'hidden' }}
          >
            {!bubble.compactIcon && (() => {
              const bubbleEmoji = sanitizeDisplayEmoji(bubble.emoji);
              return (
                <div className="pixel-bubble-head">
                  {bubbleEmoji && <span className="pixel-bubble-emoji">{bubbleEmoji}</span>}
                  <strong className="pixel-bubble-speaker">{bubble.speakerName}</strong>
                  {bubble.isPreview && <span className="pixel-bubble-tag">演示</span>}
                </div>
              );
            })()}
            <p className="pixel-bubble-text">{bubble.text}</p>
            <span className="pixel-bubble-tail" aria-hidden="true" />
          </div>
        ))}
      </div>
    </div>
  );
}
