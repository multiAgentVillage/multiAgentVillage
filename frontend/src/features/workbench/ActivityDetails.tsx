import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { activitySpeeches } from '../../api/simulation';
import type { ActivityView, RunState, DomainEvent, PublicSpeech } from '../../api/simulation';
import { campusStamp } from './campus-time';

const status: Record<string, string> = {
  scheduled: '历史规则', not_started: '未开始', waiting_host: '等待主持人', active: '正在进行',
  open: '开放参与', interrupted: '中断', ended: '已结束', not_held: '未举办', cancelled: '已取消',
};

export function ActivityDetails({ run, item, seek, initiallyOpen=false }: {
  initiallyOpen?:boolean;
  run: RunState; item: ActivityView; seek?: (e: DomainEvent) => void;
}) {
  const [expanded, setExpanded] = useState(initiallyOpen);
  const history = useQuery({
    queryKey: ['public-speech', run.run_id, item.activity_id, item.speech_count],
    queryFn: ({ signal }) => activitySpeeches(run.run_id, item.activity_id, run.last_seq, signal),
    enabled: expanded && !!item.speech_count,
  });
  const time = (ms: number) => run.campus_clock ? campusStamp(run.campus_clock, ms) : `${ms} ms`;
  const person = (id: string) => run.agents.find(a => a.agent_id === id)?.name ?? id;
  const place = (id: string) => run.locations.find(l => l.location_id === id)?.name ?? id;
  return <details open={expanded} onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary>{item.name} · {status[item.status ?? 'scheduled'] ?? item.status}</summary>
    <p>{time(item.starts_at_ms)} 至 {time(item.ends_at_ms)}</p>
    {item.description && <p>{item.description}</p>}
    <p>{item.host_agent_id ? `主持人 ${person(item.host_agent_id)}` : item.activity_type ? '自由参与' : '历史活动'} · {place(item.location_id)}</p>
    <p>参与地点　{(item.participant_location_ids ?? [item.location_id]).map(place).join('、')}</p>
    {item.first_started_at_ms != null && <p>实际开场　{time(item.first_started_at_ms)}</p>}
    <p>当前参与者　{item.listener_agent_ids?.map(person).join('、') || '暂无'}</p>
    <p>累计参与 {item.participant_count ?? 0} 人 · 公开发言 {item.speech_count ?? 0} 次</p>
    {history.isError && <button onClick={() => void history.refetch()}>读取失败，重试</button>}
    {history.isFetching && <small>正在读取发言…</small>}
    {history.data?.items.filter(e => e.seq <= run.last_seq && e.sim_time_ms <= run.sim_time_ms).map(e => {
      const speech = e.payload.public_speech as PublicSpeech;
      return <article key={e.event_id}>
        <small>{time(e.sim_time_ms)}　{seek ? <button onClick={() => seek(e)}>跳至 #{e.seq}</button> : `#${e.seq}`}</small>
        <p><strong>{person(speech.speaker_agent_id)}</strong>　{speech.message}</p>
        <small>收到发言　{speech.recipient_agent_ids.map(person).join('、')}</small>
      </article>;
    })}
  </details>;
}
