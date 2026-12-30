import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Drawer,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tooltip,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useMemo, useState } from 'react';
import { buildReplayShareUrl, copyTextToClipboard, READ_ONLY_REASON } from '../../api/access-mode';
import { listMaps } from '../../api/maps';
import { deleteRun, listRuns } from '../../api/simulation';
import type { RunListFilters, RunStatus, RunSummary } from '../../api/simulation';
import type { WorkbenchMode } from '../../stores/ui-store';
import { useAccessMode } from './useAccessMode';
import { simTime } from './Workbench';

const STATUS_META: Record<RunStatus, { label: string; color: string }> = {
  DRAFT: { label: '草稿', color: 'default' },
  READY: { label: '就绪', color: 'cyan' },
  RUNNING: { label: '运行中', color: 'green' },
  PAUSED: { label: '已暂停', color: 'gold' },
  FINISHED: { label: '已结束', color: 'blue' },
  FAILED: { label: '失败', color: 'red' },
};

function formatCreatedAt(iso?: string | null): string {
  if (!iso) return '—';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return '—';
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, '0');
  const d = String(dt.getDate()).padStart(2, '0');
  const hh = String(dt.getHours()).padStart(2, '0');
  const mm = String(dt.getMinutes()).padStart(2, '0');
  return `${y}-${m}-${d} ${hh}:${mm}`;
}

export interface RunArchiveDrawerProps {
  open: boolean;
  historyOnly?: boolean;
  onClose: () => void;
  currentRunId?: string;
  onOpenRun: (runId: string, mode: WorkbenchMode) => void;
  onRunDeleted: (deletedRunId: string) => void;
}

export function RunArchiveDrawer({
  open,
  onClose,
  currentRunId,
  onOpenRun,
  onRunDeleted, historyOnly,
}: RunArchiveDrawerProps) {
  const { readOnly, canDeleteRun } = useAccessMode();
  const client = useQueryClient();
  const [searchText, setSearchText] = useState('');
  const [statusFilter, setStatusFilter] = useState<RunStatus | 'all'>('all');
  const [modeFilter, setModeFilter] = useState<'all' | 'hybrid' | 'rule'>('all');
  const [mapFilter, setMapFilter] = useState<string>('all');
  const [deleteTarget, setDeleteTarget] = useState<RunSummary | null>(null);
  const [copiedRunId, setCopiedRunId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  const mapsQuery = useQuery({
    queryKey: ['maps'],
    queryFn: ({ signal }) => listMaps(signal),
    enabled: open,
    staleTime: Number.POSITIVE_INFINITY,
  });

  const mapOptions = useMemo(() => {
    const items = mapsQuery.data?.items ?? [];
    if (items.length === 0) {
      return [
        { value: 'all', label: '全部地图' },
        { value: 'campus-grid-v1', label: '校园格子地图 v1 (campus-grid-v1)' },
      ];
    }
    return [
      { value: 'all', label: '全部地图' },
      ...items.map((item) => ({ value: item.map_id, label: `${item.name} (${item.map_id})` })),
    ];
  }, [mapsQuery.data]);

  const filters = useMemo<RunListFilters>(() => ({
    status: statusFilter === 'all' ? undefined : statusFilter,
    simulation_mode: modeFilter === 'all' ? undefined : modeFilter,
    map_id: mapFilter === 'all' ? undefined : mapFilter,
    q: searchText.trim() || undefined,
    limit: 100,
    offset: 0,
  }), [mapFilter, modeFilter, searchText, statusFilter]);

  const archiveQuery = useQuery({
    queryKey: ['runs-archive', filters],
    queryFn: ({ signal }) => listRuns(filters, signal),
    enabled: open,
    staleTime: 2_000,
  });

  const deleteMutation = useMutation({
    mutationFn: (runId: string) => deleteRun(runId),
    onSuccess: (_res, deletedId) => {
      setDeleteTarget(null);
      setFeedback({ type: 'success', text: `已安全删除仿真存档 ${deletedId}（所属实验模板保留完好）。` });
      void client.invalidateQueries({ queryKey: ['runs'] });
      void client.invalidateQueries({ queryKey: ['runs-archive'] });
      onRunDeleted(deletedId);
    },
    onError: (err: unknown) => {
      setDeleteTarget(null);
      setFeedback({
        type: 'error',
        text: err instanceof Error ? err.message : '删除运行失败，请稍后重试。',
      });
    },
  });

  const columns: ColumnsType<RunSummary> = [
    {
      title: '运行名称 / ID',
      dataIndex: 'name',
      key: 'name',
      width: 240,
      render: (_name: string, record: RunSummary) => (
        <div className="archive-run-title">
          <div className="archive-run-name-row">
            <strong>{record.name}</strong>
            {record.run_id === currentRunId && <span className="archive-current">当前</span>}
          </div>
          <Typography.Text type="secondary" className="trace-id">{record.run_id}</Typography.Text>
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 92,
      render: (status: RunStatus) => {
        const meta = STATUS_META[status] ?? { label: status, color: 'default' };
        return <span className={"archive-state "+meta.color}>{meta.label}</span>;
      },
    },
    {
      title: '版本 / 地图',
      key: 'map',
      width: 150,
      render: (_: unknown, record: RunSummary) => {
        const version = record.schema_version ?? 1;
        return (
          <span>
            <span title={record.map_id ?? undefined}>
              {record.map_id==='tsinghua-grid-v1'?'清华园':record.map_id==='campus-grid-v1'?'校园小镇':
                record.map_id ?? (version === 2 ? '经典折线' : '经典演示')} · v{version}
            </span>
          </span>
        );
      },
    },
    {
      title: '模式 / 人数',
      key: 'mode',
      width: 118,
      render: (_: unknown, record: RunSummary) => (
        <span>
          {record.simulation_mode === 'hybrid' ? '混合' : '规则'}
          {typeof record.agent_count === 'number' && record.agent_count > 0 ? ` · ${record.agent_count}人` : ''}
        </span>
      ),
    },
    {
      title: '时长 / 事件',
      key: 'progress',
      width: 146,
      render: (_: unknown, record: RunSummary) => (
        <span className="archive-num">
          {simTime(record.sim_time_ms)} · #{record.last_seq}
        </span>
      ),
    },
    {
      title: '模型调用',
      key: 'budget',
      width: 96,
      render: (_: unknown, record: RunSummary) => (
        record.schema_version === 3
          ? <span className="archive-num">{record.model_requests_used ?? 0}/{record.max_model_requests ?? 0}</span>
          : <span>—</span>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 176,
      render: (value?: string | null) => <span className="archive-num">{formatCreatedAt(value)}</span>,
    },
    {
      title: '操作',
      key: 'actions',
      fixed: 'right',
      width: historyOnly ? 176 : 292,
      render: (_: unknown, record: RunSummary) => {
        const isRunning = record.status === 'RUNNING';
        const replayDisabled = record.last_seq === 0 && (record.status === 'DRAFT' || record.status === 'READY');
        const copied = copiedRunId === record.run_id;
        return (
          <Space size={6}>
            {!historyOnly && <Button
              size="small"
              data-testid={`archive-live-${record.run_id}`}
              onClick={() => {
                onOpenRun(record.run_id, 'live');
                onClose();
              }}
            >
              实时
            </Button>}
            <Tooltip title={replayDisabled ? '该运行尚未产生任何事件，启动后再回放' : '零 LLM 全过程回放'}>
              <Button
                size="small"
                type="primary"
                ghost
                disabled={replayDisabled}
                data-testid={`archive-replay-${record.run_id}`}
                onClick={() => {
                  onOpenRun(record.run_id, 'replay');
                  onClose();
                }}
              >
                回放
              </Button>
            </Tooltip>
            <Tooltip title={replayDisabled ? '暂无可分享回放' : '复制直达回放链接'}>
              <Button
                size="small"
                disabled={replayDisabled}
                data-testid={`archive-copy-replay-${record.run_id}`}
                onClick={() => {
                  const url = buildReplayShareUrl(window.location.origin, window.location.pathname, record.run_id);
                  void copyTextToClipboard(url).then((ok) => {
                    if (ok) {
                      setCopiedRunId(record.run_id);
                      window.setTimeout(() => setCopiedRunId((cur) => (cur === record.run_id ? null : cur)), 2000);
                    }
                  });
                }}
              >
                {copied ? '已复制' : '复制链接'}
              </Button>
            </Tooltip>
            {!historyOnly && <Tooltip title={readOnly ? READ_ONLY_REASON : !canDeleteRun ? '管理员未授权助教删除存档' : (isRunning ? '运行中的仿真不可删除，请先暂停或停止' : '删除本次仿真记录（不影响实验模板）')}>
              <Button
                size="small"
                danger
                disabled={!canDeleteRun || isRunning}
                data-testid={`archive-delete-${record.run_id}`}
                onClick={() => {
                  if (canDeleteRun) setDeleteTarget(record);
                }}
              >
                删除
              </Button>
            </Tooltip>}
          </Space>
        );
      },
    },
  ];

  const items = archiveQuery.data?.items ?? [];
  const total = archiveQuery.data?.total ?? items.length;

  return (
    <>
      <Drawer rootClassName="campus-archive"
        title={historyOnly ? "历史回放 · 只读" : `历史仿真存档（共 ${total} 条）`}
        open={open}
        onClose={onClose}
        width="min(96vw, 1320px)"
        data-testid="archive-drawer"
        extra={
          <Button
            size="small"
            loading={archiveQuery.isFetching}
            onClick={() => void archiveQuery.refetch()}
          >
            刷新
          </Button>
        }
      >
        <Space orientation="vertical" size={16} style={{ width: '100%' }}>
          <div className="archive-toolbar">
            <Input
              allowClear
              placeholder="搜索运行名称或 run_id…"
              data-testid="archive-search-input"
              aria-label="搜索历史运行"
              value={searchText}
              onChange={(event) => setSearchText(event.target.value)}
              style={{ flex: '1 1 220px' }}
            />
            <Select
              value={statusFilter}
              data-testid="archive-status-filter"
              aria-label="按运行状态筛选"
              style={{ width: 136 }}
              virtual={false}
              onChange={(value: RunStatus | 'all') => setStatusFilter(value)}
              options={[
                { value: 'all', label: '全部状态' },
                { value: 'RUNNING', label: '运行中' },
                { value: 'PAUSED', label: '已暂停' },
                { value: 'FINISHED', label: '已结束' },
                { value: 'DRAFT', label: '草稿' },
                { value: 'READY', label: '就绪' },
                { value: 'FAILED', label: '失败' },
              ]}
            />
            <Select
              value={modeFilter}
              data-testid="archive-mode-filter"
              aria-label="按仿真模式筛选"
              style={{ width: 132 }}
              virtual={false}
              onChange={(value: 'all' | 'hybrid' | 'rule') => setModeFilter(value)}
              options={[
                { value: 'all', label: '全部模式' },
                { value: 'hybrid', label: '混合模型' },
                { value: 'rule', label: '纯规则' },
              ]}
            />
            <Select
              value={mapFilter}
              data-testid="archive-map-filter"
              aria-label="按地图筛选"
              style={{ width: 200 }}
              virtual={false}
              onChange={(value: string) => setMapFilter(value)}
              options={mapOptions}
            />
          </div>

          {readOnly && (
            <Alert
              type="info"
              showIcon
              title="只读演示模式：可浏览任意历史存档、进入回放或复制直达链接；删除操作已禁用。"
              data-testid="archive-readonly-alert"
            />
          )}

          {feedback && (
            <Alert
              type={feedback.type}
              showIcon
              closable
              onClose={() => setFeedback(null)}
              title={feedback.text}
              data-testid="archive-feedback"
            />
          )}

          {archiveQuery.isError && (
            <Alert
              type="error"
              showIcon
              title="无法加载历史存档列表"
              description={archiveQuery.error.message}
            />
          )}

          <Table<RunSummary>
            rowKey="run_id"
            size="small"
            data-testid="archive-table"
            loading={archiveQuery.isPending}
            columns={columns}
            dataSource={items}
            scroll={{ x: 1170 }}
            pagination={{ pageSize: 12, hideOnSinglePage: true, showTotal: (count) => `共 ${count} 条` }}
          />
        </Space>
      </Drawer>

      <Modal
        open={canDeleteRun && Boolean(deleteTarget)}
        title="确认删除这次仿真存档？"
        okText="确认删除"
        cancelText="取消"
        okButtonProps={{
          danger: true,
          loading: deleteMutation.isPending,
          ...({ 'data-testid': 'confirm-delete-run-btn' } as Record<string, string>),
        }}
        onCancel={() => {
          if (!deleteMutation.isPending) setDeleteTarget(null);
        }}
        onOk={() => {
          if (canDeleteRun && deleteTarget) deleteMutation.mutate(deleteTarget.run_id);
        }}
      >
        {deleteTarget && (
          <Space orientation="vertical" size={12} style={{ width: '100%' }}>
            <Typography.Paragraph style={{ marginBottom: 0 }}>
              即将删除运行 <strong>{deleteTarget.name}</strong>（<code>{deleteTarget.run_id}</code>，共 #{deleteTarget.last_seq} 条事件）。
            </Typography.Paragraph>
            {deleteTarget.status === 'PAUSED' && (
              <Alert
                type="warning"
                showIcon
                title="该运行尚处于暂停态，删除后将无法恢复继续。"
              />
            )}
            <Typography.Text type="secondary">
              此操作仅清理本次仿真的运行记录、事件、记忆与快照，不会删除或修改其所属实验模板。
            </Typography.Text>
          </Space>
        )}
      </Modal>
    </>
  );
}
