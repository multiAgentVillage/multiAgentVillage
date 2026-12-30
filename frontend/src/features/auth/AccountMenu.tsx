import { useEffect, useState, type FormEvent } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, InputNumber, Modal, Switch } from 'antd';
import { fetchAccessMode, type AccessMode, type TeacherPolicy } from '../../api/access-mode';
import { jsonRequest } from '../../api/simulation';
import './account.css';

const key = ['access-mode'];
function send<T>(path: string, payload: object, method = 'POST') {
  return jsonRequest<T>('/auth/' + path, {
    method, cache: 'no-store', redirect: 'error',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
}

export function useAccessSync(access: AccessMode) {
  const client = useQueryClient();
  useEffect(() => {
    const refresh = () => { void client.invalidateQueries({ queryKey: key }); };
    const channel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('campus-access') : null;
    if (channel) channel.onmessage = refresh;
    const timer = access.loginEnabled || access.unavailable
      ? window.setInterval(() => { if (!document.hidden) refresh(); }, 15000) : undefined;
    window.addEventListener('campus:refresh-access', refresh);
    window.addEventListener('focus', refresh);
    return () => {
      channel?.close();
      window.clearInterval(timer);
      window.removeEventListener('campus:refresh-access', refresh);
      window.removeEventListener('focus', refresh);
    };
  }, [client, access.loginEnabled, access.unavailable]);
}

function notifyTabs() {
  if (typeof BroadcastChannel !== 'undefined') {
    const channel = new BroadcastChannel('campus-access');
    channel.postMessage('refresh');
    channel.close();
  }
}

export function AccountMenu({ access }: { access: AccessMode }) {
  const client = useQueryClient();
  const { message } = App.useApp();
  const [panel, setPanel] = useState<'login' | 'policy'>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [limit, setLimit] = useState<number | null>(0);
  const [allowDelete, setAllowDelete] = useState(false);
  const { role, policy } = access;

  useEffect(() => { setPanel(undefined); setError(''); }, [role]);
  if (!access.loginEnabled) return null;

  function open(kind: 'login' | 'policy') {
    setLimit(policy?.max_requests ?? 0);
    setAllowDelete(policy?.can_delete ?? false);
    setError('');
    setPanel(kind);
  }

  async function submit(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      let next: AccessMode;
      if (panel === 'policy') {
        if (limit === null) { setError('请填写每局请求上限。'); return; }
        const saved = await send<TeacherPolicy>('teacher-policy', { max_requests: limit, can_delete: allowDelete }, 'PUT');
        next = { ...access, policy: saved };
        void message.success('助教权限已保存');
      } else {
        if (panel === 'login' && event) {
          if (!window.isSecureContext) { setError('请从 HTTPS 或本机入口登录。'); return; }
          const form = event.currentTarget;
          const values = new FormData(form);
          const attempt = send('login', { username: String(values.get('username')).trim(), password: values.get('password') });
          form.querySelector<HTMLInputElement>('input[type=password]')!.value = '';
          await attempt;
        } else {
          await send('logout', {});
        }
        client.removeQueries({ queryKey: ['model-session'] });
        client.removeQueries({ queryKey: ['presets'] });
        next = await fetchAccessMode();
        if (panel === 'login' && !next.role) { setError('登录状态未保存，请检查浏览器 Cookie 和访问地址。'); return; }
      }
      await client.cancelQueries({ queryKey: key });
      client.setQueryData(key, next);
      notifyTabs();
      setPanel(undefined);
    } catch (e) {
      const text = e instanceof Error ? e.message : '操作未完成，请重试。';
      if (panel) setError(text);
      else void message.error(text);
    } finally { setBusy(false); }
  }

  return <>
    <div className="account-strip">
      {!role ? <button type="button" data-testid="auth-open" onClick={() => open('login')}>管理员登录</button> : <>
        <span>{role === 'admin' ? '管理员' : '助教'} · {role}</span>
        {role === 'admin' && <button type="button" data-testid="policy-open" onClick={() => open('policy')}>助教权限</button>}
        <button type="button" data-testid="auth-logout" disabled={busy} onClick={() => void submit()}>退出登录</button>
      </>}
    </div>
    {role === 'teacher' && policy && <p className="account-note" data-testid="teacher-rights">
      {policy.max_requests ? '每局模型请求上限 ' + policy.max_requests + ' 次' : '仅限纯规则'} · {policy.can_delete ? '可删除存档' : '不可删除存档'}
    </p>}
    <Modal open={!!panel} className="account-modal" width={430} footer={null} destroyOnHidden
      title={panel === 'login' ? '工作台登录' : '助教权限'} closable={!busy}
      onCancel={() => { if (!busy) setPanel(undefined); }}>
      <form onSubmit={submit} className="account-form">
        {panel === 'login' ? <>
          <p>管理员和助教均可在此登录。</p>
          <label>网页账号<input name="username" autoComplete="username" placeholder="admin 或 teacher" required maxLength={64} /></label>
          <label>密码<input name="password" type="password" autoComplete="current-password" required maxLength={256} /></label>
        </> : <>
          <label htmlFor="teacher-limit">每局模型请求上限（次）</label>
          <InputNumber id="teacher-limit" min={0} max={100000} precision={0} value={limit} onChange={setLimit} />
          <p>设为 0 时仅限纯规则。调整上限不会停止正在运行的实验，也不会改写已有存档。</p>
          <div className="account-switch"><span>允许删除存档</span>
            <Switch aria-label="允许删除存档" checked={allowDelete} onChange={setAllowDelete}/></div>
          {allowDelete && <Alert type="warning" title="助教将能删除共享的非运行中存档，删除后无法恢复。" />}
        </>}
        {error && <Alert showIcon type="error" title={error} />}
        <Button type="primary" htmlType="submit" data-testid="auth-submit" loading={busy}>
          {panel === 'login' ? '登录工作台' : '保存权限'}
        </Button>
      </form>
    </Modal>
  </>;
}
