import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Empty, Layout, Select, Space, Spin, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { listRuns } from './api/simulation';
import type { RunListResponse, RunSummary } from './api/simulation';
import { ExperimentEditor } from './features/workbench/ExperimentEditor';
import { RunArchiveDrawer } from './features/workbench/RunArchiveDrawer';
import { readSession, writeSession } from './features/workbench/session';
import { Workbench } from './features/workbench/Workbench';
import { useUiStore } from './stores/ui-store';
import type { WorkbenchMode } from './stores/ui-store';

const { Content, Header, Footer } = Layout;

export default function App() {
  const client = useQueryClient();
  const [archiveOpen, setArchiveOpen] = useState(false);
  const runs = useQuery({
    queryKey: ['runs'],
    queryFn: ({ signal }) => listRuns({ limit: 100 }, signal),
    refetchInterval: 10_000,
    refetchOnWindowFocus: true,
  });
  const runId = useUiStore((state) => state.selectedRunId);
  const selectRun = useUiStore((state) => state.selectRun);
  const openRun = useUiStore((state) => state.openRun);

  useEffect(() => {
    if (!runId && runs.data?.items[0]) {
      const saved = readSession<string>('campus-run');
      selectRun(runs.data.items.find((run) => run.run_id === saved)?.run_id ?? runs.data.items[0].run_id);
    }
  }, [runs.data, runId, selectRun]);

  function chooseRun(id: string, mode: WorkbenchMode = 'live') {
    writeSession('campus-run', id);
    openRun(id, mode);
  }

  function created(run: RunSummary) {
    client.setQueryData<RunListResponse>(['runs'], (current) => {
      const rest = current?.items.filter((item) => item.run_id !== run.run_id) ?? [];
      return {
        items: [run, ...rest],
        total: (current?.total ?? rest.length) + 1,
      };
    });
    chooseRun(run.run_id, 'live');
    void client.invalidateQueries({ queryKey: ['runs'] });
  }

  function handleRunDeleted(deletedId: string) {
    const remaining = runs.data?.items.filter((item) => item.run_id !== deletedId) ?? [];
    client.setQueryData<RunListResponse>(['runs'], (current) => {
      if (!current) return { items: [], total: 0 };
      const filtered = current.items.filter((item) => item.run_id !== deletedId);
      return {
        items: filtered,
        total: Math.max(0, current.total - 1),
      };
    });
    if (runId === deletedId) {
      const fallback = remaining[0]?.run_id;
      if (fallback) {
        writeSession('campus-run', fallback);
        openRun(fallback, 'live');
      } else {
        selectRun(undefined);
      }
    }
  }

  const totalRuns = runs.data?.total ?? runs.data?.items.length ?? 0;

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
            <div className="run-selector-row">
              <Select
                id="run-select"
                aria-label="选择运行"
                value={runId}
                onChange={(value) => chooseRun(value, 'live')}
                virtual={false}
                loading={runs.isPending}
                placeholder="选择一个运行"
                style={{ flex: 1, minWidth: 0 }}
                options={runs.data?.items.map((run) => ({
                  value: run.run_id,
                  label: `${run.name} · ${run.run_id.slice(0, 8)}`,
                }))}
              />
              <Button
                data-testid="open-archive-drawer"
                onClick={() => setArchiveOpen(true)}
              >
                <Space size={4}>
                  <span>历史存档</span>
                  {totalRuns > 0 && <span>({totalRuns})</span>}
                </Space>
              </Button>
            </div>
          </div>
        </div>
        {runs.isPending && <Spin description="正在读取运行列表…" />}
        {runs.isError && (
          <Alert
            className="page-alert"
            type="error"
            showIcon
            title="暂时无法获取运行列表"
            description={runs.error.message}
            action={<Button onClick={() => void runs.refetch()}>重新连接</Button>}
          />
        )}
        <ExperimentEditor onRunCreated={created} />
        {runId ? <Workbench key={runId} runId={runId} /> : !runs.isPending && !runs.isError && (
          <div className="empty-workspace"><Empty description="还没有运行。打开校园模板，保存实验后即可创建。" /></div>
        )}
        <RunArchiveDrawer
          open={archiveOpen}
          onClose={() => setArchiveOpen(false)}
          currentRunId={runId}
          onOpenRun={chooseRun}
          onRunDeleted={handleRunDeleted}
        />
      </Content>
      <Footer className="app-footer">校园涌现</Footer>
    </Layout>
  );
}
