import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { listRuns, type RunSummary } from './api/simulation';
import { ExperimentEditor } from './features/workbench/ExperimentEditor';
import { RunArchiveDrawer } from './features/workbench/RunArchiveDrawer';
import { readSession, writeSession } from './features/workbench/session';
import { useAccessMode } from './features/workbench/useAccessMode';
import { AccountMenu, useAccessSync } from './features/auth/AccountMenu';
import { Workbench } from './features/workbench/Workbench';
import { MenuVista } from './features/workbench/MenuVista';
import { useUiStore, type WorkbenchMode } from './stores/ui-store';

function route() {
  const [page,id] = location.hash.slice(1).split('/');
  try {
    return {page, id:id && decodeURIComponent(id)};
  } catch {
    return {page:'', id:undefined};
  }
}
export default function App() {
  const [view,setView]=useState(route);
  const [archive,setArchive]=useState<'archive'|'history'>();
  const access = useAccessMode();
  const { readOnly } = access;
  useAccessSync(access);
  const dirty=useRef(false);
  const restoring=useRef(false);
  const client=useQueryClient();
  const open=useUiStore(s=>s.openRun);
  const mode=useUiStore(s=>s.workbenchMode);
  const id=useUiStore(s=>s.selectedRunId);
  const runs=useQuery({queryKey:['runs'],queryFn:({signal})=>listRuns({limit:100},signal),
    refetchInterval:10000,enabled:!view.id});
  function navigate(path='') {
    if(dirty.current && !confirm('当前配置尚未保存，确定离开？')) return;
    dirty.current=false;
    history.pushState(null,'',location.pathname+location.search+'#'+path);
    setView(route());
  }
  useEffect(()=>{
    const back=()=>{
      if(restoring.current){restoring.current=false;return}
      if(dirty.current && !confirm('放弃未保存的修改？')) {
        restoring.current=true;
        history.forward();
        return;
      }
      dirty.current=false; setArchive(undefined); setView(route());
    };
    const unload=(event:BeforeUnloadEvent)=>{if(dirty.current)event.preventDefault()};
    window.addEventListener('popstate',back);
    window.addEventListener('beforeunload',unload);
    return ()=>{window.removeEventListener('popstate',back);window.removeEventListener('beforeunload',unload)};
  },[]);
  const runPage=view.id && (view.page==='live'||view.page==='replay');
  useEffect(()=>{
    if(runPage && view.id) {
      open(view.id,view.page as WorkbenchMode);
      writeSession('campus-run',view.id);
    }
  },[view,open,runPage]);
  function choose(run:string, target:WorkbenchMode='live') { navigate(target+'/'+encodeURIComponent(run)); }
  function created(run:RunSummary) {
    dirty.current=false;
    if(run.status==='DRAFT')writeSession('validate:'+run.run_id,true);
    void client.invalidateQueries({queryKey:['runs']});
    choose(run.run_id);
  }
  function home(){void client.invalidateQueries({queryKey:['runs']});navigate()}
  if(runPage) return id===view.id && mode===view.page
    ? <Workbench key={id+mode} runId={id!} home={home} switchMode={target=>choose(id!,target)}/>
    : <div className="loading-campus">正在进入校园…</div>;
  if(view.page==='setup'||view.page==='manage') return <main className="setup-room">
    <header><button className="wood" onClick={home}>‹ 主菜单</button>
    <h1>{view.page==='setup'?'新建实验':'实验管理'}{readOnly && <span className="readonly-pill" data-testid="readonly-setup-badge">只读浏览</span>}</h1>
    <button className="wood" onClick={()=>setArchive('archive')}>运行存档</button></header>
    <ExperimentEditor onRunCreated={created} onDirty={dirty}/>
    <RunArchiveDrawer open={!!archive} onClose={()=>setArchive(undefined)} onOpenRun={choose}
      onRunDeleted={()=>void client.invalidateQueries({queryKey:['runs']})}/>
  </main>;
  const items=runs.data?.items??[];
  const current=items.find(item=>item.run_id===readSession('campus-run'))??items[0];
  return <main className="title-screen">
    <MenuVista/>
    <section className="menu-board">
      <h1>校园涌现</h1>
      {readOnly && access.loaded && <p className="readonly-pill" data-testid="readonly-mode-badge">
        {access.unavailable ? '权限服务暂不可用 · 仅可浏览' : access.wrongOrigin ? '请通过指定的工作台地址登录' :
          access.loginEnabled ? '访客模式 · 可浏览配置与历史回放' : '只读演示入口 · 可浏览配置与历史回放'}
      </p>}
      <AccountMenu access={access} />
      <nav>{['新建实验','继续实验','历史回放','实验管理'].map((label,i)=>
        <button className="wood" key={label} disabled={i===1&&!current}
          onClick={()=>[()=>navigate('setup'),()=>choose(current.run_id,readOnly&&current.last_seq>0?'replay':'live'),()=>setArchive('history'),()=>navigate('manage')][i]()}>
          {label}</button>)}</nav>
      {runs.isError?<button onClick={()=>void runs.refetch()}>运行列表读取失败 · 重试</button>:
        current&&<small>最近实验　{current.name}</small>}
    </section>
    <aside>{items.filter(item=>item.status==='RUNNING').map(r=>
      <button key={r.run_id} onClick={()=>choose(r.run_id)}>● {r.name} 正在运行　{r.simulation_mode==='hybrid'?
        '预算 '+r.model_requests_used+' / '+r.max_model_requests:'纯规则'}</button>)}</aside>
    <RunArchiveDrawer key={archive} open={!!archive} historyOnly={archive==='history'} onClose={()=>setArchive(undefined)}
      currentRunId={current?.run_id} onOpenRun={choose} onRunDeleted={()=>void client.invalidateQueries({queryKey:['runs']})}/>
  </main>
}
