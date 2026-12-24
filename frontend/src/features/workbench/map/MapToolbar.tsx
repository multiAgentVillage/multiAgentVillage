import { Button, Space, Tooltip } from 'antd';
import type { CameraCommandKind } from './types';

interface MapToolbarProps {
  interactions?: import('react').ReactNode;
  zoomPercent: number;
  selectedAgentName?: string;
  followSelectedAgent: boolean;
  showLabels: boolean;
  showAllNameplates: boolean;
  hasBackgroundAgents: boolean;
  expanded: boolean;
  previewAvailable: boolean;
  previewEnabled: boolean;
  onCameraCommand: (kind: CameraCommandKind) => void;
  onToggleFollow: () => void;
  onToggleLabels: () => void;
  onToggleAllNameplates: () => void;
  onToggleExpand: () => void;
  onTogglePreview: () => void;
}

export function MapToolbar({
  interactions,
  zoomPercent,
  selectedAgentName,
  followSelectedAgent,
  showLabels,
  showAllNameplates,
  hasBackgroundAgents,
  expanded,
  previewAvailable,
  previewEnabled,
  onCameraCommand,
  onToggleFollow,
  onToggleLabels,
  onToggleAllNameplates,
  onToggleExpand,
  onTogglePreview,
}: MapToolbarProps) {
  return (
    <div className="map-toolbar" role="toolbar" aria-label="地图视角控制">
      {interactions}
      <Space size={6} wrap>
        <Button
          size="small"
          data-testid="map-zoom-out"
          aria-label="缩小地图"
          onClick={() => onCameraCommand('zoom-out')}
        >
          −
        </Button>
        <span className="map-zoom-readout" data-testid="map-zoom-level">
          {zoomPercent}%
        </span>
        <Button
          size="small"
          data-testid="map-zoom-in"
          aria-label="放大地图"
          onClick={() => onCameraCommand('zoom-in')}
        >
          +
        </Button>
        <Button
          size="small"
          data-testid="map-reset-view"
          onClick={() => onCameraCommand('reset')}
        >
          重置全览
        </Button>
      </Space>

      <Space size={6} wrap>
        <Tooltip title={selectedAgentName ? `镜头自动跟随 ${selectedAgentName}（手动拖拽可解除）` : '请先选中一名角色'}>
          <Button
            size="small"
            type={followSelectedAgent ? 'primary' : 'default'}
            disabled={!selectedAgentName}
            data-testid="map-follow-toggle"
            aria-pressed={followSelectedAgent}
            onClick={onToggleFollow}
          >
            {followSelectedAgent && selectedAgentName ? `跟随中：${selectedAgentName}` : '跟随角色'}
          </Button>
        </Tooltip>

        <Button
          size="small"
          type={showLabels ? 'primary' : 'default'}
          ghost={showLabels}
          data-testid="map-labels-toggle"
          aria-pressed={showLabels}
          onClick={onToggleLabels}
        >
          地标标签
        </Button>

        {hasBackgroundAgents && (
          <Tooltip title="全景优先选中、发言及主持角色，开启后展示全部名牌">
            <Button
              size="small"
              type={showAllNameplates ? 'primary' : 'default'}
              ghost={showAllNameplates}
              data-testid="map-all-nameplates-toggle"
              aria-pressed={showAllNameplates}
              onClick={onToggleAllNameplates}
            >
              全部名牌
            </Button>
          </Tooltip>
        )}

        {previewAvailable && (
          <Tooltip title="仅前端本地只读预览：注入示例对话气泡与特殊字符，不写入后端">
            <Button
              size="small"
              type={previewEnabled ? 'primary' : 'default'}
              data-testid="toggle-preview-bubbles"
              aria-pressed={previewEnabled}
              onClick={onTogglePreview}
            >
              {previewEnabled ? '关闭气泡演示' : '气泡演示'}
            </Button>
          </Tooltip>
        )}

        <Button
          size="small"
          data-testid="map-expand-toggle"
          aria-pressed={expanded}
          onClick={onToggleExpand}
        >
          {expanded ? '收起视口' : '宽屏展开'}
        </Button>
      </Space>
    </div>
  );
}
