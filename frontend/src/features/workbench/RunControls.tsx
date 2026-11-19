import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Popconfirm, Space } from 'antd';
import { ApiError, isMockMode } from '../../api/client';
import { getCommand, submitControl } from '../../api/simulation';
import type { CommandReceipt, ControlRequest, ControlType, DomainEvent, RunStatus } from '../../api/simulation';
import { allowed, controlLabels, controlOutcome } from './control-state';
import { newRequestId } from './event-state';

interface Attempt { request: ControlRequest; receipt?: CommandReceipt; error?: string; uncertain?: boolean }
function restore(key: string): Attempt | undefined {
  try {
    const a = JSON.parse(sessionStorage.getItem(key) ?? 'null') as Attempt | null;
    return a && Object.hasOwn(controlLabels, a.request?.type) && typeof a.request.request_id === 'string'
      ? { ...a, uncertain: !a.receipt && !a.error || a.uncertain } : undefined;
  } catch { return undefined; }
}

export function RunControls({ runId, status, events, connected }: { runId: string; status: RunStatus; events: DomainEvent[]; connected: boolean }) {
  const key = `control:${isMockMode() ? 'mock' : 'api'}:${runId}`;
  const [attempt, setAttempt] = useState<Attempt | undefined>(() => restore(key));
  const [sending, setSending] = useState(false);
  const lock = useRef(false);
  const client = useQueryClient();
  const receipt = useQuery({
    queryKey: ['command', runId, attempt?.receipt?.command_id],
    queryFn: ({ signal }) => getCommand(runId, attempt!.receipt!.command_id, signal),
    enabled: !!attempt?.receipt && controlOutcome(attempt.request.type, attempt.receipt, events) === 'waiting',
    refetchInterval: 500,
  });
  const current = receipt.data ?? attempt?.receipt;
  const outcome = attempt ? controlOutcome(attempt.request.type, current, events) : undefined;
  useEffect(() => {
    if (receipt.data) setAttempt(a => a ? { ...a, receipt: receipt.data } : a);
  }, [receipt.data]);
  useEffect(() => {
    try { if (attempt) sessionStorage.setItem(key, JSON.stringify(attempt)); } catch { /* Storage may be disabled. */ }
  }, [key, attempt]);
  useEffect(() => {
    if (outcome === 'applied' || outcome === 'noop') {
      void client.invalidateQueries({ queryKey: ['run', runId] });
      void client.invalidateQueries({ queryKey: ['runs'] });
    }
  }, [outcome, client, runId]);
  async function send(request: ControlRequest) {
    if (lock.current) return;
    lock.current = true;
    setSending(true);
    const pending = { request };
    setAttempt(pending);
    try { sessionStorage.setItem(key, JSON.stringify(pending)); } catch { /* Continue without persistence. */ }
    try {
      const result = await submitControl(runId, request);
      setAttempt({ request, receipt: result });
      void client.invalidateQueries({ queryKey: ['events', runId] });
    } catch (error) {
      setAttempt({ request, error: error instanceof Error ? error.message : '提交失败', uncertain: !(error instanceof ApiError) || !error.status || error.status >= 500 });
    } finally { setSending(false); lock.current = false; }
  }
  const busy = sending || !!attempt?.uncertain || (!!attempt?.receipt && outcome === 'waiting');
  function start(type: ControlType) { void send({ request_id: newRequestId(), type, schema_version: 1, payload: {} }); }
  return <div className="run-controls">
    <Space wrap>
      {(Object.keys(controlLabels) as ControlType[]).map(type => type === 'StopRun'
        ? <Popconfirm key={type} title="停止这个运行？" description="停止后将保留最终位置，不能继续。" okText="确认停止" cancelText="取消" onConfirm={() => start(type)} disabled={busy || !connected || !allowed[status].includes(type)}>
          <Button danger disabled={busy || !connected || !allowed[status].includes(type)}>停止</Button></Popconfirm>
        : <Button key={type} type={type === 'StartRun' || type === 'ResumeRun' ? 'primary' : 'default'} disabled={busy || !connected || !allowed[status].includes(type)} onClick={() => start(type)}>{controlLabels[type]}</Button>)}
      {!connected && <span className="muted">连接恢复并同步后可操作</span>}
    </Space>
    {attempt && <Alert className="control-feedback" showIcon type={outcome === 'rejected' || attempt.error && !attempt.uncertain ? 'error' : outcome === 'applied' || outcome === 'noop' ? 'success' : 'info'}
      title={outcome === 'applied' ? `${controlLabels[attempt.request.type]}已生效` : outcome === 'noop' ? attempt.request.type === 'ValidateConfig' ? '配置已校验' : '已是目标状态' : outcome === 'rejected' ? `已拒绝：${current?.reason}` : sending ? '正在提交' : attempt.uncertain ? '响应未确认，请重试原请求' : attempt.error ?? '已接收，等待本命令对应的权威事件'}
      description={<Space wrap>{attempt.error && <span>{attempt.error}</span>}{receipt.isError && <span>回执查询失败，正在重试</span>}{attempt.uncertain && <Button disabled={!connected || sending} onClick={() => void send(attempt.request)}>重试原控制请求</Button>}</Space>} />}
  </div>;
}
