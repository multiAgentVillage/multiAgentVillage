import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Empty, Layout, Select, Space, Spin, Tabs, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { listRuns } from './api/simulation';
import { Workbench } from './features/workbench/Workbench';
import { useUiStore } from './stores/ui-store';
import { Experiments } from './features/experiments/Experiments';
import { isMockMode } from './api/client';

const { Content, Header, Footer } = Layout;

export default function App() {
  const [tab, setTab] = useState('workbench');
  const runs = useQuery({
    queryKey: ['runs'], queryFn: ({ signal }) => listRuns(signal),
    refetchInterval: 10_000, refetchOnWindowFocus: true,
  });
  const runId = useUiStore((state) => state.selectedRunId);
  const selectRun = useUiStore((state) => state.selectRun);
  useEffect(() => {
    if (!runId && runs.data?.items[0]) selectRun(runs.data.items[0].run_id);
  }, [runs.data, runId, selectRun]);

  return (
    <Layout className="app-shell">
      <Header className="app-header">
        <a className="brand" href="/">校园涌现<span>CAMPUS EMERGENCE</span></a>
        <Space><Tag className="stage-tag">W2 · 规则运行闭环</Tag><a className="mode-link" href={isMockMode() ? '/' : '/?mock=1'}>{isMockMode() ? '连接真实服务' : 'Mock 演示'}</a></Space>
      </Header>
      <Content className="app-content">
        <div className="workspace-heading">
          <div>
            <Typography.Text className="eyebrow">多智能体仿真沙盒</Typography.Text>
            <h1>校园工作台</h1>
            <Typography.Paragraph type="secondary">配置校园实验，观察角色在日程、规则与信息中行动。</Typography.Paragraph>
          </div>
          <div className="run-selector">
            <label className="field-label" htmlFor="run-select">选择运行</label>
            <Select id="run-select" aria-label="选择运行" value={runId} onChange={selectRun}
              loading={runs.isPending} placeholder="选择一个运行" style={{ width: '100%' }}
              options={runs.data?.items.map((run) => ({ value: run.run_id, label: `${run.name} · ${run.run_id}` }))} />
          </div>
        </div>
        {isMockMode() && <Alert className="page-alert" type="warning" showIcon title="Mock 演示模式 · 浏览器本地数据" description={<Space wrap><span>当前用于前端验收，不代表真实服务联调通过。刷新会演示重启暂停恢复。</span><Button size="small" onClick={() => sessionStorage.setItem('mock-next-fault', 'lost')}>下次命令响应丢失</Button><Button size="small" onClick={() => sessionStorage.setItem('mock-next-fault', '409')}>下次命令 409</Button><Button size="small" onClick={() => sessionStorage.setItem('mock-next-fault', 'rejected')}>下次命令被拒绝</Button><Button size="small" onClick={() => sessionStorage.setItem('mock-next-fault', 'noop')}>下次命令 No-op</Button><Button size="small" onClick={() => { localStorage.removeItem('campus-w2-mock-v1'); for (const key of Object.keys(sessionStorage)) if (key.includes(':mock') || key === 'mock-next-fault') sessionStorage.removeItem(key); window.location.reload(); }}>重置演示数据</Button></Space>} />}
        <Tabs activeKey={tab} onChange={setTab} items={[
          { key: 'experiments', label: '模板与实验', children: <Experiments onRun={id => { selectRun(id); setTab('workbench'); }} /> },
          { key: 'workbench', label: '运行工作台', children: <>
        {runs.isPending && <Spin description="正在读取运行列表…" />}
        {runs.isError && <Alert className="page-alert" type="error" showIcon title="暂时无法获取运行列表"
          description={runs.error.message} action={<Button onClick={() => void runs.refetch()}>重新连接</Button>} />}
        {!runs.isPending && !runs.isError && runs.data?.items.length === 0 && (
          <div className="empty-workspace"><Empty description={
            <Space orientation="vertical"><span>还没有可观察的运行</span>
              <Typography.Text type="secondary">从固定校园模板保存实验，即可创建第一个运行。</Typography.Text>
              <Button type="primary" onClick={() => setTab('experiments')}>配置第一个实验</Button>
            </Space>
          } /></div>
        )}
        {runId && <Workbench key={runId} runId={runId} />}
          </> },
        ]} />
      </Content>
      <Footer className="app-footer">校园涌现 · 配置 → 校验 → 运行 → 观察 · 软件工程课程设计</Footer>
    </Layout>
  );
}
