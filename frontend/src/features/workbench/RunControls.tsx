import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Modal, Space, Tooltip } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { READ_ONLY_REASON } from '../../api/access-mode';
import { ApiError } from '../../api/client';
import { getCommand, getRunState, submitCommand } from '../../api/simulation';
import type { CommandReceipt, ControlKind, ControlRequest, DomainEvent, RunStatus } from '../../api/simulation';
import { findAppliedControl, isUnchangedControl } from './control-state';
import { newRequestId } from './event-state';
import { readSession, writeSession } from './session';
import { useAccessMode } from './useAccessMode';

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

export function RunControls({ runId, status, events, connected, home }: {
  home:()=>void;
  runId: string; status: RunStatus; events: DomainEvent[]; connected: boolean;
}) {
  const { readOnly } = useAccessMode();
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
  const accepted = attempt?.phase === 'accepted' && result?.status!=='applied' && !applied && !rejected && !unchanged;
  const pending = accepted || attempt?.phase === 'sending' || attempt?.phase === 'uncertain';

  function store(value: Attempt) {
    setAttempt(value);
    writeSession(key, value);
  }

  async function send(request: ControlRequest) {
    if (readOnly || !connected || inFlight.current) return;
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
    if (readOnly) return;
    void send({ type: kind, request_id: newRequestId(), schema_version: 1, payload: {} });
  }

  const label = applied ? '已生效' : unchanged ? '已是目标状态' : rejected ? '已拒绝' : accepted ? '已接收'
    : attempt?.phase === 'sending' ? '提交中' : attempt?.phase === 'uncertain' ? '等待确认' : '提交失败';

  const [menu,setMenu]=useState(false);
  const [pauseId,setPauseId]=useState('');
  const [exitId,setExitId]=useState('');
  const success=Boolean(applied||result?.status==='applied');
  const confirmingPause = !!pauseId && pauseId===attempt?.request.request_id && success && status==='RUNNING' && !unchanged;
  const confirmingResume = !!exitId && exitId===attempt?.request.request_id && success && status==='PAUSED';
  const menuBusy = Boolean(pending || confirmingPause || confirmingResume);
  const ownPause=status==='PAUSED' && success && !unchanged && pauseId===attempt?.request.request_id;
  function openMenu(){
    setMenu(true);
    setPauseId('');
    if(!readOnly && status==='RUNNING' && connected && !pending){
      const id=newRequestId();setPauseId(id);
      void send({type:'PauseRun',request_id:id,schema_version:1,payload:{}});
    }
  }
  function resumeHome(){
    if (readOnly) return;
    const id=newRequestId();setExitId(id);
    void send({type:'ResumeRun',request_id:id,schema_version:1,payload:{}});
  }
  useEffect(()=>{
    if(exitId && exitId===attempt?.request.request_id && success && status==='RUNNING' && connected){
      setExitId('');home();
    }
  },[exitId,attempt,success,status,connected,home]);
  useEffect(()=>{
    if(!readOnly && connected && !pending && status==='DRAFT' && readSession('validate:'+runId)){
      writeSession('validate:'+runId,undefined);perform('ValidateConfig');
    }
  });
  useEffect(()=>{
    const listener=(e:KeyboardEvent)=>{
      if(e.defaultPrevented||e.repeat||menu||confirmStop||document.querySelector('.ant-modal-wrap:not([style*="display: none"])'))return;
      if((e.target as Element)?.closest('input,textarea,select,[contenteditable=true],.ant-select'))return;
      if(e.key==='Escape'){e.preventDefault();openMenu()}
      if(!readOnly && e.code==='Space' && !(e.target as Element)?.closest('button,[role=button],[role=slider]') && connected && !pending && ['RUNNING','PAUSED'].includes(status)){
        e.preventDefault();perform(status==='RUNNING'?'PauseRun':'ResumeRun')
      }
    };
    window.addEventListener('keydown',listener);
    return ()=>window.removeEventListener('keydown',listener);
  });
  const feedback=attempt && !success && <Alert type={rejected||attempt.phase==='error'?'error':'warning'} showIcon
    data-testid="control-feedback" title={label} description={result?.reason ?? attempt.reason}
    action={attempt.phase==='uncertain' && <Button disabled={readOnly||!connected} onClick={()=>void send(attempt.request)}>重试原命令</Button>}/>;
  return <div className="run-controls">
    <Button className="menu-trigger" onClick={openMenu}>☰ 菜单</Button>
    {controls.filter(c=>c.statuses.includes(status)&&c.kind!=='StopRun'&&!(c.kind==='ValidateConfig'&&status==='READY')).map(c=>
      <Tooltip key={c.kind} title={readOnly ? READ_ONLY_REASON : undefined}>
        <Button type="primary" disabled={readOnly||!connected||pending} data-testid={'control-'+c.kind} onClick={()=>perform(c.kind)}>{c.label}</Button>
      </Tooltip>)}
    {!menu&&feedback}
    <Modal open={menu} title="校园菜单" footer={null} onCancel={()=>{setExitId('');setMenu(false)}} maskClosable={!menuBusy}>
      {readOnly ? <p>{READ_ONLY_REASON}</p>
        : !connected?<p>连接中断，操作状态待确认。</p>:<p>{menuBusy?'正在等待实验确认…':status==='PAUSED'?'仿真已暂停':status==='RUNNING'?'仿真仍在运行':'当前状态 · '+status}</p>}
      {feedback}
      <Space orientation="vertical">
        <Button type="primary" disabled={menuBusy} onClick={()=>{setMenu(false); if(!readOnly&&ownPause&&connected)perform('ResumeRun')}}>{ownPause?'继续实验':'返回校园'}</Button>
        {status==='RUNNING'&&<Tooltip title={readOnly ? READ_ONLY_REASON : undefined}><Button disabled={readOnly||menuBusy||!connected} onClick={openMenu}>暂停实验</Button></Tooltip>}
        <Button disabled={!readOnly&&(menuBusy||status==='RUNNING'||!connected)} onClick={home}>{readOnly?'返回主菜单':status==='PAUSED'?'保持暂停并返回主菜单':'返回主菜单'}</Button>
        {!readOnly&&!connected&&<Button onClick={home}>返回主菜单（状态未确认）</Button>}
        {!readOnly&&ownPause&&<Button disabled={menuBusy||!connected} onClick={resumeHome}>保持运行并返回主菜单</Button>}
        {['RUNNING','PAUSED'].includes(status)&&<Tooltip title={readOnly ? READ_ONLY_REASON : undefined}><Button danger disabled={readOnly||menuBusy||!connected} data-testid="control-StopRun" onClick={()=>setConfirmStop(true)}>结束实验</Button></Tooltip>}
      </Space>
    </Modal>
    <Modal open={confirmStop} title="停止这次运行？" okText="确认停止" cancelText="取消" okButtonProps={{ danger: true, disabled: readOnly || !connected }}
      onCancel={() => setConfirmStop(false)} onOk={() => { setConfirmStop(false); perform('StopRun'); }}>
      停止后保留当前角色位置和事件记录。
    </Modal>
  </div>;
}
