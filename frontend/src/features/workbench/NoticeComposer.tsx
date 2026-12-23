import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, Input, Select, Space, Tag, Tooltip, Typography } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import { READ_ONLY_REASON } from '../../api/access-mode';
import { ApiError } from '../../api/client';
import { getCommand, publishNotice } from '../../api/simulation';
import type { AgentSummary, DomainEvent, NoticeRequest, RunStatus } from '../../api/simulation';
import { findAppliedNotice, makeNoticeRequest, newRequestId } from './event-state';
import { useAccessMode } from './useAccessMode';

interface Attempt {
  request: NoticeRequest;
  commandId?: string;
  phase: 'sending' | 'accepted' | 'uncertain' | 'rejected' | 'error';
  reason?: string;
}

function restoreAttempt(runId: string): Attempt | undefined {
  try {
    const value = JSON.parse(sessionStorage.getItem(`notice-attempt:${runId}`) ?? 'null') as Attempt | null;
    if (!value || typeof value.request?.request_id !== 'string'
      || value.request.type !== 'PublishNotice' || value.request.schema_version !== 1
      || typeof value.request.payload?.content !== 'string'
      || !Array.isArray(value.request.payload.recipient_agent_ids)
      || !value.request.payload.recipient_agent_ids.every((id) => typeof id === 'string')
      || !['sending', 'accepted', 'uncertain', 'rejected', 'error'].includes(value.phase)) return undefined;
    if (value.commandId !== undefined && typeof value.commandId !== 'string') return undefined;
    return { ...value, phase: value.phase === 'sending' ? 'uncertain' : value.phase };
  } catch { return undefined; }
}

export function NoticeComposer({ runId, status, events, connected, agents = [] }: {
  runId: string; status: RunStatus; events: DomainEvent[]; connected: boolean; agents?: AgentSummary[];
}) {
  const { readOnly } = useAccessMode();
  const client = useQueryClient();
  const [attempt, setAttempt] = useState<Attempt | undefined>(() => restoreAttempt(runId));
  const [content, setContent] = useState(() => restoreAttempt(runId)?.request.payload.content
    ?? '读书会将在图书馆静谧研习隔间举行，欢迎同学们参加。');
  const [recipientIds, setRecipientIds] = useState<string[]>(
    () => restoreAttempt(runId)?.request.payload.recipient_agent_ids ?? [],
  );
  const appliedEvent = findAppliedNotice(events, attempt?.commandId);
  const inFlight = useRef(false);
  const mutation = useMutation({
    mutationFn: (request: NoticeRequest) => publishNotice(runId, request), retry: false,
  });
  const receipt = useQuery({
    queryKey: ['command', runId, attempt?.commandId],
    queryFn: ({ signal }) => getCommand(runId, attempt!.commandId!, signal),
    enabled: Boolean(connected && attempt?.commandId && !appliedEvent && attempt.phase !== 'rejected'),
    refetchInterval: 2_000, refetchOnWindowFocus: true,
  });

  useEffect(() => {
    try {
      if (attempt) sessionStorage.setItem(`notice-attempt:${runId}`, JSON.stringify(attempt));
    } catch { /* A blocked sessionStorage must not prevent publication. */ }
  }, [attempt, runId]);

  useEffect(() => {
    if (receipt.data?.status === 'rejected') {
      const reason = receipt.data.reason ?? '通知未通过运行规则校验。';
      setAttempt((current) => current ? { ...current, phase: 'rejected', reason } : current);
    }
  }, [receipt.data?.status, receipt.data?.reason]);

  const validAgentIdSet = useMemo(() => new Set(agents.map((a) => a.agent_id)), [agents]);
  const effectiveRecipients = useMemo(
    () => recipientIds.filter((id) => validAgentIdSet.has(id)),
    [recipientIds, validAgentIdSet],
  );
  const coreAgentIds = useMemo(
    () => agents.filter((a) => (a.tier ?? 'core') === 'core').map((a) => a.agent_id),
    [agents],
  );
  const selectedBackgroundCount = useMemo(
    () => agents.filter((a) => a.tier === 'background' && effectiveRecipients.includes(a.agent_id)).length,
    [agents, effectiveRecipients],
  );
  const recipientOptions = useMemo(
    () => agents.map((agent) => ({
      value: agent.agent_id,
      label: `${agent.name}（${agent.tier === 'background' ? '背景' : '核心'} · ${agent.location_name ?? '移动中'}）`,
    })),
    [agents],
  );

  async function send(request: NoticeRequest) {
    if (readOnly || !connected || inFlight.current) return;
    inFlight.current = true;
    setAttempt({ request, phase: 'sending' });
    try {
      const result = await mutation.mutateAsync(request);
      setAttempt({
        request, commandId: result.command_id,
        phase: result.status === 'rejected' ? 'rejected' : 'accepted',
        reason: result.reason ?? undefined,
      });
      void client.invalidateQueries({ queryKey: ['events', runId] });
    } catch (error) {
      const uncertain = !(error instanceof ApiError) || !error.status || error.status >= 500;
      setAttempt({
        request, phase: uncertain ? 'uncertain' : 'error',
        reason: error instanceof ApiError && error.status === 409
          ? '请求标识已被用于不同内容，发生冲突。请新建一条通知。'
          : error instanceof Error ? error.message : '无法提交通知。',
      });
    } finally { inFlight.current = false; }
  }

  const waiting = !appliedEvent && (attempt?.phase === 'sending' || attempt?.phase === 'accepted');
  const locked = readOnly || waiting || attempt?.phase === 'uncertain';
  const isTargeted = effectiveRecipients.length > 0;
  const label = appliedEvent ? '已生效'
    : attempt?.phase === 'accepted' ? '已接收'
    : attempt?.phase === 'rejected' ? '已拒绝'
    : attempt?.phase === 'sending' ? '提交中'
    : attempt?.phase === 'uncertain' ? '等待确认' : '提交失败';
  const type = appliedEvent ? 'success' : attempt?.phase === 'error' || attempt?.phase === 'rejected'
    ? 'error' : attempt?.phase === 'uncertain' ? 'warning' : 'info';

  return (
    <Card
      title="发布活动通知"
      className="notice-card"
      extra={isTargeted
        ? <Tag color="purple">定向 {effectiveRecipients.length} 人</Tag>
        : <Tag color="cyan">全体广播</Tag>}
    >
      <form onSubmit={(event) => {
        event.preventDefault();
        if (!locked && content.trim() && status === 'RUNNING') {
          void send(makeNoticeRequest(content, newRequestId(), effectiveRecipients));
        }
      }}>
        {agents.length > 0 && (
          <div className="notice-recipient-bar">
            <div className="notice-recipient-head">
              <label className="field-label" htmlFor="notice-recipients" style={{ marginBottom: 0 }}>
                收件范围（留空为全体广播）
              </label>
              <Space size={6}>
                <Button size="small" type={!isTargeted ? 'primary' : 'default'} ghost={!isTargeted}
                  disabled={locked} data-testid="notice-select-broadcast"
                  onClick={() => setRecipientIds([])}>
                  全体广播
                </Button>
                {coreAgentIds.length > 0 && coreAgentIds.length < agents.length && (
                  <Button size="small" disabled={locked} data-testid="notice-select-core"
                    onClick={() => setRecipientIds(coreAgentIds)}>
                    仅核心({coreAgentIds.length})
                  </Button>
                )}
              </Space>
            </div>
            <Select
              id="notice-recipients"
              data-testid="notice-recipients"
              mode="multiple"
              allowClear
              showSearch
              optionFilterProp="label"
              maxTagCount="responsive"
              style={{ width: '100%' }}
              placeholder="留空发送全体广播；或搜索选择 1–25 名定向收件角色"
              value={effectiveRecipients}
              options={recipientOptions}
              disabled={locked}
              onChange={(values: string[]) => setRecipientIds(values)}
            />
          </div>
        )}
        <label className="field-label" htmlFor="notice-content">通知内容</label>
        <Input.TextArea id="notice-content" value={content} onChange={(event) => setContent(event.target.value)}
          rows={3} maxLength={2000} showCount disabled={locked}
          placeholder="例如：读书会改到图书馆静谧研习隔间举行，欢迎同学们参加。" />
        <div className="composer-actions">
          <Typography.Text type="secondary">
            {isTargeted
              ? (selectedBackgroundCount > 0
                ? `定向通知：已选 ${effectiveRecipients.length} 人（含 ${selectedBackgroundCount} 名背景角色，将升级触发模型响应）。`
                : `定向通知：仅发送给已选 ${effectiveRecipients.length} 名角色并唤醒决策。`)
              : '全体广播：全员写入记忆；仅唤醒核心角色自主决策，背景角色不消耗模型预算。'}
          </Typography.Text>
          <Tooltip title={readOnly ? READ_ONLY_REASON : undefined}>
            <Button type="primary" htmlType="submit"
              aria-label={isTargeted ? '发布定向通知' : '发布全体通知'}
              data-testid="notice-submit"
              aria-busy={attempt?.phase === 'sending'} loading={attempt?.phase === 'sending'}
              disabled={readOnly || !connected || locked || !content.trim() || status !== 'RUNNING'}>
              {isTargeted ? `发布定向通知（${effectiveRecipients.length}人）` : '发布全体通知'}
            </Button>
          </Tooltip>
        </div>
        {readOnly && <Alert type="info" showIcon data-testid="notice-readonly-alert" title="只读演示模式：暂不支持发送活动通知。" />}
        {!readOnly && status !== 'RUNNING' && <Alert type="warning" showIcon title="当前运行未处于运行中状态，暂不能发布通知。" />}
      </form>
      {attempt && (
        <div className="notice-feedback" aria-live="polite" data-testid="command-feedback">
          <Alert type={type} showIcon title={<span data-testid="command-status">{label}</span>}
            description={
              <Space orientation="vertical" size={5} style={{ width: '100%' }}>
                <span>{appliedEvent ? `通知已生效，对应事件 #${appliedEvent.seq}。`
                  : attempt.phase === 'accepted' ? '命令已保存，正在等待对应的权威事件。'
                    : attempt.phase === 'sending' ? '正在提交通知…'
                      : attempt.phase === 'uncertain' ? '尚未确认服务端是否已接收。重试会沿用原请求标识与原内容。'
                        : attempt.reason}</span>
                {attempt.phase === 'uncertain' && attempt.reason && <Typography.Text type="secondary">{attempt.reason}</Typography.Text>}
                <Typography.Text className="trace-id" data-testid="command-id">
                  {attempt.commandId ? `命令 ${attempt.commandId}` : `请求 ${attempt.request.request_id}`}
                </Typography.Text>
                {attempt.phase === 'uncertain' && <Button disabled={!connected} onClick={() => void send(attempt.request)}>重试原请求</Button>}
                {receipt.isError && !appliedEvent && <Typography.Text type="warning">回执查询暂时失败，将自动重试：{receipt.error.message}</Typography.Text>}
              </Space>
            } />
        </div>
      )}
    </Card>
  );
}
