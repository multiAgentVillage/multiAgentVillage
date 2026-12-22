export type FacingDirection = 'down' | 'left' | 'right' | 'up';

export type SpritePhase = 'idle' | 'moving' | 'paused' | 'disconnected' | 'stopped';

export interface ResolvedAgentPose {
  agentId: string;
  name: string;
  spriteKey: string;
  x: number;
  y: number;
  direction: FacingDirection;
  phase: SpritePhase;
  moving: boolean;
  actionId: string | null;
  emoji: string | null;
  activityDescription: string | null;
  chattingWith: string | null;
  tier: 'core' | 'background' | 'player';
  selected: boolean;
}

export interface SpeechBubbleModel {
  isPublic?: boolean;
  compactIcon?: boolean;
  fullText?: string;
  id: string;
  eventId: string;
  agentId: string;
  speakerName: string;
  toAgentId: string | null;
  text: string;
  emoji: string | null;
  startedAtMs: number;
  expiresAtMs: number;
  opacity: number;
  isPreview: boolean;
}

export interface MapLabelModel {
  id: string;
  text: string;
  worldX: number;
  worldY: number;
  kind: 'sector' | 'arena' | 'spot' | 'legacy';
  noteCount: number;
  isOpen: boolean;
}

export interface ProjectedAgentOverlay {
  agentId: string;
  screenX: number;
  screenY: number;
  worldX: number;
  worldY: number;
  direction: FacingDirection;
  phase: SpritePhase;
  actionId: string | null;
  spriteKey: string;
  nameplateOffsetX: number;
  nameplateOffsetY: number;
  nameplateShifted: boolean;
  nameplateVisible: boolean;
  badgeVisible: boolean;
  sharedCount?: number;
  visible: boolean;
}

export interface ProjectedBubbleOverlay {
  id: string;
  width: number;
  agentId: string;
  screenX: number;
  screenY: number;
  anchorX: number;
  anchorY: number;
  tailSide: 'bottom' | 'left' | 'right';
  opacity: number;
  visible: boolean;
}

export interface ProjectedLabelOverlay {
  id: string;
  screenX: number;
  screenY: number;
  visible: boolean;
}

export interface ProjectedOverlayFrame {
  displayTimeMs: number;
  frozen: boolean;
  zoom: number;
  viewportWidth: number;
  viewportHeight: number;
  agents: ProjectedAgentOverlay[];
  bubbles: ProjectedBubbleOverlay[];
  labels: ProjectedLabelOverlay[];
}

export type CameraCommandKind = 'reset' | 'zoom-in' | 'zoom-out' | 'focus-selected';

export type CameraCommand =
  | { id: number; kind: CameraCommandKind }
  | { id: number; kind: 'locate'; locationId: string }
  | { id: number; kind: 'sector'; sectorId: string };

export interface ReplayFrameSample {
  run: import('../../../api/simulation.ts').RunState;
  events: import('../../../api/simulation.ts').DomainEvent[];
  timeMs: number;
  seq: number;
}

export interface ReplayDrive {
  playing: boolean;
  speed: number;
  durationMs: number;
  targetTimeMs: number;
  seekVersion: number;
  projectAt: (timeMs: number) => ReplayFrameSample | null;
  onTick: (timeMs: number, seq: number, ended: boolean) => void;
}
