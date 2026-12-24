import { useState } from 'react';
import { Alert, Button, Divider, Modal, Typography } from 'antd';
import type { MapPublicView } from '../../api/maps';
import type { RunState } from '../../api/simulation';
import { newRequestId } from '../../api/request-id';
import { ObjectEditor, type Draft } from './ObjectEditor';
import { ObjectDetails } from './ObjectDetails';
import { useObjectCommand } from './object-api';
import type { ObjectSelection } from './types';

type Props = {
  run: RunState;
  info: MapPublicView;
  editable: boolean;
  panel: ObjectSelection | null;
  onPanel: (value: ObjectSelection | null) => void;
  picking: boolean;
  onPicking: (value: boolean) => void;
};

const reasons: Record<string, string> = {
  objects_disabled: '当前实验未开启世界物体。',
  placement_disabled: '当前运行禁止投放和移除。',
  missing_arena: '这格没有房间归属，请改用公开可见或重新选点。',
  invalid_object_tile: '这个位置无法通行，请选择房间内的地板或室外道路。',
  stale_object: '物体已移动或已被移除，请查看最新状态。',
  object_held: '角色正在携带这件物体。',
  invalid_object_text: '请检查名称和说明，避免换行或控制字符。',
  invalid_run_state: '请在仿真运行时操作。',
  object_limit: '已达到实验配置的物体数量上限。',
};

export function ObjectPanel({ run, info, editable, panel, onPanel, picking, onPicking }: Props) {
  const [draft, setDraft] = useState<Draft>({ name: '', description: '', portable: true, visibility: 'room' });
  const { name, description, portable, visibility } = draft;
  const { send, pending, result, pollFailed, disabled } = useObjectCommand(run.run_id, editable);
  const tile = panel?.tile;
  const objects = run.world_objects ?? [];
  const full = objects.length >= (run.object_settings?.max_objects ?? 128);
  const place = () => {
    if (disabled || full || !tile || !name.trim()) return;
    send.mutate({
      type: 'PlaceObject', request_id: newRequestId(), schema_version: 1,
      payload: { name: name.trim(), description: description.trim(), portable, visibility,
        tile_x: tile.x, tile_y: tile.y },
    });
  };

  return <>
    <Button size="small" type={picking ? 'primary' : 'default'} onClick={() => {
      onPicking(false);
      onPanel({ placing: false });
    }}>{picking ? '点击地图选点 · 取消' : `世界物体 · ${objects.length}`}</Button>
    <Modal title="世界物体" open={panel !== null && !picking} footer={null} zIndex={10020}
      width={540} onCancel={() => onPanel(null)}>
      {editable && <ObjectEditor info={info} draft={draft} setDraft={setDraft} tile={tile}
        onPanel={onPanel} onPicking={onPicking} place={place} disabled={disabled || full}
        pending={pending} reacts={Boolean(run.object_settings?.enable_ai_reaction)} />}
      {editable && full && <Alert type="warning" title={reasons.object_limit} />}
      {!editable && <Typography.Text type="secondary">当前为只读视图</Typography.Text>}
      {send.isError && <Alert type="warning" title="提交结果未知，使用原请求编号重试可避免重复投放"
        action={<Button disabled={!editable} onClick={() => send.variables && send.mutate(send.variables)}>重试</Button>} />}
      {pending && <Alert type="info" title={pollFailed ? '正在重新查询命令结果' : '等待后端确认'} />}
      {result?.status === 'rejected' && <Alert type="error" title={reasons[result.reason ?? ''] ?? result.reason ?? '命令被拒绝'} />}
      {result?.status === 'applied' && <Alert type="success" title={send.variables?.type === 'PlaceObject' ? '已投放' : '已移除'} />}
      <Divider />
      <ObjectDetails run={run} info={info} panel={panel} onPanel={onPanel} editable={editable}
        disabled={disabled} onRemove={o => {
          if (!disabled) send.mutate({ type: 'RemoveObject', schema_version: 1, request_id: newRequestId(),
            payload: { object_id: o.object_id, version: o.version } });
        }} />
    </Modal>
  </>;
}
