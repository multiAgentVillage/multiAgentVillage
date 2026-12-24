import { Button, Checkbox, Input, Select, Space, Typography } from 'antd';
import type { MapPublicView } from '../../api/maps';
import type { ObjectSelection, Tile, WorldObject } from './types';

export type Draft = Pick<WorldObject, 'name' | 'description' | 'portable' | 'visibility'>;

type Props = {
  info: MapPublicView;
  draft: Draft;
  setDraft: (next: Draft) => void;
  tile?: Tile;
  onPanel: (value: ObjectSelection) => void;
  onPicking: (value: boolean) => void;
  place: () => void;
  pending: boolean;
  disabled: boolean;
  reacts: boolean;
};

export function ObjectEditor({ info, draft, setDraft, tile, onPanel, onPicking, place,
                               pending, disabled, reacts }: Props) {
  const { name, description, visibility, portable } = draft;
  const arena = (id: string) => info.arenas.find(a => a.arena_id === id)?.name ?? '室外';
  return (
    <Space orientation="vertical" style={{ width: '100%' }}>
        <Input aria-label="物体名称" maxLength={40} showCount value={name}
          placeholder="物体名称，例如 遗失的学生证" onChange={e => setDraft({ ...draft, name: e.target.value })} />
        <Input aria-label="物体描述" maxLength={240} showCount value={description}
          placeholder="可供角色阅读的线索，例如 背面写着请送到图书馆"
          onChange={e => setDraft({ ...draft, description: e.target.value })} />
        <Space wrap>
          <Select<'room' | 'public'> aria-label="可见范围" value={visibility} onChange={v => setDraft({ ...draft, visibility: v })}
            options={[{ value: 'room', label: '仅同房间' }, { value: 'public', label: '公开 · 附近可见' }]} />
          <Checkbox checked={portable} onChange={e => setDraft({ ...draft, portable: e.target.checked })}>
            {portable ? '允许角色携带' : '固定展示'}
          </Checkbox>
        </Space>
        <Select<string> aria-label="投放地点" style={{ width: '100%' }} placeholder="选择房间内的地点，或在地图上点选"
          value={tile ? `${tile.x},${tile.y}` : undefined}
          options={info.spots.map(s => ({ value: `${s.tile.x},${s.tile.y}`, label: arena(s.arena_id) + ' · ' + s.name }))}
          onChange={value => {
            const [x, y] = value.split(',').map(Number);
            onPanel({ tile: { x, y }, placing: true });
          }} />
        <Space wrap>
          <Button onClick={() => onPicking(true)}>地图选点</Button>
          <Button type="primary" loading={pending} disabled={disabled || !name.trim() || !tile}
            onClick={place}>确认投放{tile && ` (${tile.x}, ${tile.y})`}</Button>
        </Space>
        <Typography.Text type="secondary">{reacts ? '在时间线筛选“物体互动”，查看角色反应。' : '已关闭 AI 感知与反应。玩家仍可按实验设置操作物体。'}</Typography.Text>
      </Space>
  );
}
