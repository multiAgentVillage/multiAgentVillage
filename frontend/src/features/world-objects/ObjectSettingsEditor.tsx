import { Checkbox, InputNumber, Space, Switch, Typography } from 'antd';
import type { ObjectSettings } from './types';

const defaults: ObjectSettings = {
  enabled: false, max_objects: 128, allow_user_placement: true,
  allow_agent_pickup: true, allow_agent_hiding: true, enable_ai_reaction: true,
};

type Props = {
  value?: ObjectSettings;
  disabled: boolean;
  onChange: (value: ObjectSettings) => void;
};

export function ObjectSettingsEditor({ value, disabled, onChange }: Props) {
  const settings = { ...defaults, ...value };
  const update = (patch: Partial<ObjectSettings>) => onChange({ ...settings, ...patch });
  return (
    <div style={{ marginBlock: 12, padding: 14, border: '1px solid #8a9d9b55', borderRadius: 10 }}>
      <Space orientation="vertical" size={8}>
        <Space wrap>
          <Switch aria-label="启用世界物体" checked={settings.enabled} disabled={disabled}
            onChange={enabled => update({ enabled })} />
          <strong>世界物体</strong>
          <Typography.Text type="secondary">保存实验后对新运行生效</Typography.Text>
        </Space>
        {settings.enabled && <>
          <Space wrap>
            <Checkbox checked={settings.allow_user_placement} disabled={disabled}
              onChange={e => update({ allow_user_placement: e.target.checked })}>观察者投放与移除</Checkbox>
            <Checkbox checked={settings.enable_ai_reaction} disabled={disabled}
              onChange={e => update({ enable_ai_reaction: e.target.checked })}>AI 感知与反应</Checkbox>
            <Checkbox checked={settings.allow_agent_pickup} disabled={disabled || !settings.enable_ai_reaction}
              onChange={e => update({ allow_agent_pickup: e.target.checked })}>允许拾取</Checkbox>
            <Checkbox checked={settings.allow_agent_hiding}
              disabled={disabled || !settings.enable_ai_reaction || !settings.allow_agent_pickup}
              onChange={e => update({ allow_agent_hiding: e.target.checked })}>允许藏匿</Checkbox>
          </Space>
          <Space wrap>
            <label htmlFor="world-object-limit">物体数量上限</label>
            <InputNumber id="world-object-limit" min={1} max={512} precision={0} value={settings.max_objects}
              disabled={disabled} onChange={n => { if (typeof n === 'number') update({ max_objects: n }); }} />
            <Typography.Text type="secondary">1–512 件，包含角色携带的物体</Typography.Text>
          </Space>
        </>}
      </Space>
    </div>
  );
}
