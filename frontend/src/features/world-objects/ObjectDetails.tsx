import { Button, Popconfirm, Space, Tag } from 'antd';
import type { MapPublicView } from '../../api/maps';
import type { RunState } from '../../api/simulation';
import type { ObjectSelection, WorldObject } from './types';

type Props = {
  run: RunState;
  info: MapPublicView;
  panel: ObjectSelection | null;
  onPanel: (value: ObjectSelection) => void;
  editable: boolean;
  disabled: boolean;
  onRemove: (o: WorldObject) => void;
};

export function ObjectDetails({ run, info, panel, onPanel, editable, disabled, onRemove }: Props) {
  const tile = panel?.tile;
  const objects = (run.world_objects ?? []).filter(o => o.holder_id || !o.map_id || o.map_id === info.map_id);
  const listed = tile && !panel?.placing
    ? objects.filter(o => o.tile_x === tile.x && o.tile_y === tile.y) : objects;
  const arena = (id: string | null) => info.arenas.find(a => a.arena_id === id)?.name ?? '室外';
  return <>
      <Space>
        <strong>{tile && !panel?.placing ? '当前格位' : '全部物体'} · {listed.length}</strong>
        {tile && !panel?.placing && <Button size="small" onClick={() => onPanel({ placing: false })}>查看全部</Button>}
      </Space>
      <div style={{ maxHeight: '34vh', overflowY: 'auto', overflowWrap: 'anywhere' }}>
        {listed.map(o => <div key={o.object_id} style={{ paddingBlock: 10, borderBottom: '1px solid #8883' }}>
          <Space wrap>
            <strong>{o.name}</strong>
            <Tag color={o.hidden ? 'purple' : o.portable ? 'gold' : 'cyan'}>
              {o.hidden ? '已藏匿' : o.portable ? '可携带' : '固定展示'}
            </Tag>
            <span>{o.holder_id ? (run.agents.find(a => a.agent_id === o.holder_id)?.name ?? o.holder_id) + ' 携带中'
              : `${arena(o.arena_id)} (${o.tile_x}, ${o.tile_y}) · ${o.visibility === 'room' ? '同房间' : '公开'}`}</span>
            {editable && !o.holder_id && <Popconfirm title="从地面移除这件物体？" onConfirm={() => onRemove(o)}><Button type="link" danger size="small" disabled={disabled}>移除</Button></Popconfirm>}
          </Space>
          <div>{o.description}</div>
        </div>)}
        {!listed.length && <p>这里暂时没有物体。</p>}
      </div>
  </>;
}
