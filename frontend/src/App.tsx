import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Empty, Layout, Select, Spin, Typography } from 'antd';
import { useEffect } from 'react';
import { listRuns } from './api/simulation';
import type { RunSummary } from './api/simulation';
import { Workbench } from './features/workbench/Workbench';
import { ExperimentEditor } from './features/workbench/ExperimentEditor';
import { readSession, writeSession } from './features/workbench/session';
import { useUiStore } from './stores/ui-store';

const { Content, Header, Footer } = Layout;

export default function App() {
  const client = useQueryClient();
  const runs = useQuery({
    queryKey: ['runs'], queryFn: ({ signal }) => listRuns(signal),
    refetchInterval: 10_000, refetchOnWindowFocus: true,
  });
  const runId = useUiStore((state) => state.selectedRunId);
  const selectRun = useUiStore((state) => state.selectRun);
  useEffect(() => {
    if (!runId && runs.data?.items[0]) {
      const saved = readSession<string>('campus-run');
      selectRun(runs.data.items.find((run) => run.run_id === saved)?.run_id ?? runs.data.items[0].run_id);
    }
  }, [runs.data, runId, selectRun]);

  function chooseRun(id: string) {
    writeSession('campus-run', id);
    selectRun(id);
  }

  function created(run: RunSummary) {
    client.setQueryData<{ items: RunSummary[] }>(['runs'], (current) => ({
      items: [run, ...(current?.items.filter((item) => item.run_id !== run.run_id) ?? [])],
    }));
    chooseRun(run.run_id);
    void client.invalidateQueries({ queryKey: ['runs'] });
  }

  return (
    <Layout className="app-shell">
      <Header className="app-header">
        <a className="brand" href="/">校园涌现<span>CAMPUS EMERGENCE</span></a>
      </Header>
      <Content className="app-content">
        <div className="workspace-heading">
          <div>
            <Typography.Text className="eyebrow">多智能体仿真沙盒</Typography.Text>
            <h1>校园工作台</h1>
          </div>
          <div className="run-selector">
            <label className="field-label" htmlFor="run-select">选择运行</label>
            <Select id="run-select" aria-label="选择运行" value={runId} onChange={chooseRun} virtual={false}
              loading={runs.isPending} placeholder="选择一个运行" style={{ width: '100%' }}
              options={runs.data?.items.map((run) => ({ value: run.run_id, label: `${run.name} · ${run.run_id.slice(0, 8)}` }))} />
          </div>
        </div>
        {runs.isPending && <Spin description="正在读取运行列表…" />}
        {runs.isError && <Alert className="page-alert" type="error" showIcon title="暂时无法获取运行列表"
          description={runs.error.message} action={<Button onClick={() => void runs.refetch()}>重新连接</Button>} />}
        <ExperimentEditor onRunCreated={created} />
        {runId ? <Workbench key={runId} runId={runId} /> : !runs.isPending && !runs.isError && (
          <div className="empty-workspace"><Empty description="还没有运行。打开校园模板，保存实验后即可创建。" /></div>
        )}
      </Content>
      <Footer className="app-footer">校园涌现</Footer>
    </Layout>
  );
}
