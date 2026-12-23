import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Select, Space, Switch } from 'antd';
import { useRef, useState } from 'react';
import { READ_ONLY_REASON } from '../../api/access-mode';
import {jsonRequest} from '../../api/simulation';
import { useAccessMode } from './useAccessMode';

export type Intent={preset:string;version:string};
type Access={personal?:boolean;configured:boolean;required?:string;error?:string}&Intent;
const modelPath=(id:string)=>'/runs/'+encodeURIComponent(id)+'/model-access';
const send=(path:string,method:string,data?:object)=>jsonRequest<Access>(path,{
  method,redirect:'error',body:data?JSON.stringify(data):undefined,cache:'no-store',
  headers:{'Content-Type':'application/json','X-Campus-Action':'model'}
});
export function usePersonal(enabled=true){
  const presets=useQuery({queryKey:['presets'],enabled,queryFn:()=>jsonRequest<{
    enabled:boolean;items:{id:string;model:string}[]}>('/model-presets')});
  const session=useQuery({queryKey:['model-session'],enabled:enabled&&!!presets.data?.enabled,
    queryFn:()=>send('/model-session','GET'),staleTime:0,refetchInterval:60000});
  return {presets:presets.data,session:session.data,failed:presets.isError||session.isError,
    pending:presets.isPending||!!(presets.data?.enabled&&session.isPending)};
}
export function ModelSettings({model,personal,toggle,runId,required,onPending}:{
  onPending?:(v:boolean)=>void;model:ReturnType<typeof usePersonal>;personal:boolean;toggle?:(v:boolean)=>void;runId?:string;required?:string;
}){
  const { readOnly } = useAccessMode();
  const {presets,session}=model;
  const [choice,pick]=useState<string>();
  const preset=required??choice??session?.preset??'deepseek';
  const key=useRef<HTMLInputElement>(null);
  const client=useQueryClient();
  const [busy,lock]=useState(false);
  const [error,setError]=useState('');
  async function submit(clear=false){
    if(busy || readOnly)return;
    if (!window.isSecureContext) {
      if(key.current) key.current.value='';
      setError('个人密钥仅限 HTTPS 或本机环境。');
      return;
    }
    if(!clear&&!key.current?.value&&(!runId||preset!==session?.preset)){
      setError('请输入密钥后再确认。');return;
    }
    lock(true);setError('');
    try{
      let next=session;
      const input=key.current!;
      if(clear||input.value){
        const request=send('/model-session',clear?'DELETE':'PUT',clear?undefined:{preset,key:input.value.trim()});
        input.value='';
        next=await request;
        client.setQueryData(['model-session'],next);
        toggle?.(!clear);onPending?.(false);
      }
      if(runId&&!clear&&next?.configured)await send(modelPath(runId),'PUT',{version:next.version});
      await client.invalidateQueries({queryKey:['model-access']});
    }catch{setError('配置失败，请核对当前会话、供应商及密钥。')}
    finally{lock(false)}
  }
  if(readOnly)return <p data-testid="personal-model-readonly">{READ_ONLY_REASON} 个人模型配置已禁用。</p>;
  if(model.failed)return <Alert type="error" title="无法读取凭据状态，暂不可创建混合运行"/>;
  if(model.pending)return <p>正在读取模型配置…</p>;
  if(!presets?.enabled||!window.isSecureContext)return <p>个人密钥未开放或连接不安全。
    {personal&&toggle?<Button onClick={()=>toggle(false)}>改用服务器配置</Button>:'使用服务器原有设置。'}</p>;
  return <div className="personal-model">
    <h3>个人 API Key</h3>
    {toggle&&<Switch checked={personal} onChange={v=>{if(!v&&key.current)key.current.value='';toggle(v)}} checkedChildren="个人额度" unCheckedChildren="服务器配置"/>}
    <p>仅当前会话复用。费用由个人承担，保存不会试调用。替换只影响后续实验，清除将撤销本会话全部绑定。</p>
    <Space wrap>
      <Select aria-label="供应商" disabled={!!required||busy} value={preset} onChange={v=>{onPending?.(true);pick(v);toggle?.(true);if(key.current)key.current.value=''}}
        options={presets.items.map(p=>({label:p.id+' · '+p.model,value:p.id}))}/>
      <input ref={key} type="password" aria-label="个人 API Key" placeholder="输入个人 API Key" autoComplete="off"
        onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();void submit()}}} onInput={()=>{toggle?.(true);onPending?.(true)}} disabled={busy}/>
      <Button htmlType="button" loading={busy} onClick={()=>void submit()}>{runId?'确认绑定':'设置密钥'}</Button>
      <Button danger disabled={busy} onClick={()=>{if(confirm('撤销本会话所有运行的个人密钥？'))void submit(true)}}>清除</Button>
    </Space>
    <p role="status">{error||(session?.configured?'已配置 · '+session.preset+'（未试调用）':'尚未配置有效密钥')}</p>
  </div>;
}

export function ModelStatus({runId,expanded}:{runId:string;expanded:boolean}){
  const {data,isError}=useQuery({queryKey:['model-access',runId],queryFn:()=>send(modelPath(runId),'GET'),refetchInterval:5000,retry:false});
  const model=usePersonal(!!data?.personal&&expanded);
  if(isError)return <Alert type="warning" title="无法确认模型访问权限，请检查原会话"/>;
  if(!data?.personal)return null;
  return <>
    {!data.configured&&<Alert type="warning" title={'个人模型不可用 · '+((data.error==='insufficient_quota'||data.error==='http_402'?'供应商额度不足，请在监控面板重新绑定':data.error?'供应商鉴权失败，请在监控面板重新绑定':'请在监控面板重新绑定'))}/>}
    {expanded&&<ModelSettings model={model} personal runId={runId} required={data.required}/>}
  </>;
}
