import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Modal, Space } from 'antd';
import { useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import { getCommand, getRunState, submitCommand } from '../../api/simulation';
import type { CommandReceipt, ControlKind, ControlRequest, DomainEvent, RunStatus } from '../../api/simulation';
import { findAppliedControl, isUnchangedControl } from './control-state';
import { newRequestId } from './event-state';
import { readSession, writeSession } from './session';

interface Attempt {
  request: ControlRequest;
  phase: 'sending' | 'accepted' | 'uncertain' | 'error';
  receipt?: CommandReceipt;
  reason?: string;
}

const controls: { kind: ControlKind; label: string; statuses: RunStatus[] }[] = [
  { kind: 'ValidateConfig', label: '校验配置', statuses: ['DRAFT', 'READY'] },
  { kind: 'StartRun', label: '启动', statuses: ['READY'] },
  { kind: 'PauseRun', label: '暂停', statuses: ['RUNNING'] },
  { kind: 'ResumeRun', label: '继续', statuses: ['PAUSED'] },
  { kind: 'StopRun', label: '停止', statuses: ['RUNNING', 'PAUSED'] },
];

export function RunControls({ runId, status, events, connected }: {
  runId: string; status: RunStatus; events: DomainEvent[]; connected: boolean;
}) {
  const client = useQueryClient();
  const key = `control-attempt:${runId}`;
  const [attempt, setAttempt] = useState<Attempt | undefined>(() => {
    const value = readSession<Attempt>(key);
    return value?.phase === 'sending' ? { ...value, phase: 'uncertain' } : value;
  });
  const [confirmStop, setConfirmStop] = useState(false);
  const inFlight = useRef(false);
  const commandId = attempt?.receipt?.command_id;
  const applied = attempt && findAppliedControl(events, attempt.request.type, commandId);
  const receipt = useQuery({
    queryKey: ['control', runId, commandId],
    queryFn: ({ signal }) => getCommand(runId, commandId!, signal),
    enabled: Boolean(connected && commandId && !applied && attempt?.receipt?.status !== 'rejected'
      && !isUnchangedControl(attempt!.request.type, attempt?.receipt)),
    refetchInterval: (query) => {
      const result = query.state.data;
      return result?.status === 'rejected' || result?.status === 'applied' ? false : 500;
    },
  });
  const result = receipt.data ?? attempt?.receipt;
  const unchanged = Boolean(attempt && isUnchangedControl(attempt.request.type, result));
  const rejected = result?.status === 'rejected';
  const accepted = attempt?.phase === 'accepted' && !applied && !rejected && !unchanged;
  const pending = accepted || attempt?.phase === 'sending' || attempt?.phase === 'uncertain';

  function store(value: Attempt) {
    setAttempt(value);
    writeSession(key, value);
  }

  async function send(request: ControlRequest) {
    if (!connected || inFlight.current) return;
    inFlight.current = true;
    store({ request, phase: 'sending' });
    let response: CommandReceipt;
    try {
      response = await submitCommand(runId, request);
    } catch (error) {
      const uncertain = !(error instanceof ApiError) || error.status === undefined || error.status >= 500;
      store({ request, phase: uncertain ? 'uncertain' : 'error', reason: error instanceof Error ? error.message : '暂时无法提交命令。' });
      return;
    } finally {
      inFlight.current = false;
    }
    store({ request, receipt: response, phase: 'accepted' });
    // The standard state and event polls still retry if this immediate fetch fails.
    void client.fetchQuery({ queryKey: ['run', runId], staleTime: 0,
      queryFn: ({ signal }) => getRunState(runId, signal), retry: false,
    }).then(() => client.invalidateQueries({ queryKey: ['events', runId] })).catch(() => {});
  }

  function perform(kind: ControlKind) {
    void send({ type: kind, request_id: newRequestId(), schema_version: 1, payload: {} });
  }

  const label = applied ? '已生效' : unchanged ? '已是目标状态' : rejected ? '已拒绝' : accepted ? '已接收'
    : attempt?.phase === 'sending' ? '提交中' : attempt?.phase === 'uncertain' ? '等待确认' : '提交失败';

  return <div className="run-controls">
    <Space wrap>
      {controls.map(({ kind, label, statuses }) => <Button key={kind} data-testid={`control-${kind}`}
        type={kind === 'StartRun' || kind === 'ResumeRun' ? 'primary' : 'default'} danger={kind === 'StopRun'}
        disabled={!connected || pending || !statuses.includes(status)}
        onClick={() => kind === 'StopRun' ? setConfirmStop(true) : perform(kind)}>{label}</Button>)}
    </Space>
    <Modal open={confirmStop} title="停止这次运行？" okText="确认停止" cancelText="取消" okButtonProps={{ danger: true, disabled: !connected }}
      onCancel={() => setConfirmStop(false)} onOk={() => { setConfirmStop(false); perform('StopRun'); }}>
      停止后保留当前角色位置和事件记录。
    </Modal>
    {attempt && <Alert className="editor-feedback" aria-live="polite" data-testid="control-feedback"
      data-command-id={commandId} data-request-id={attempt.request.request_id} showIcon
      type={applied || unchanged ? 'success' : rejected || attempt.phase === 'error' ? 'error' : attempt.phase === 'uncertain' ? 'warning' : 'info'}
      title={label} description={applied ? `事件 #${applied.seq} · ${applied.type}`
        : unchanged ? attempt.request.type === 'ValidateConfig' ? '配置已校验。' : undefined
          : accepted ? '等待本次命令的结果事件。' : result?.reason ?? attempt.reason}
      action={attempt.phase === 'uncertain' && <Button disabled={!connected} onClick={() => void send(attempt.request)}>重试原命令</Button>} />}
  </div>;
}
