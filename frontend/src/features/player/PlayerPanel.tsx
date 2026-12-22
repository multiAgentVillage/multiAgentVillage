import { useEffect, useState } from 'react';
import type { DomainEvent, RunState } from '../../api/simulation';
import type { usePlayer } from './usePlayer';
import './player.css';

type Props = { run: RunState; events: DomainEvent[]; controls: ReturnType<typeof usePlayer>; focus: () => void };

export function PlayerPanel({ run, events, controls: c, focus }: Props) {
  const [message, setMessage] = useState('');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [room, setRoom] = useState(false);
  const [note, setNote] = useState('');
  const [folded, setFolded] = useState(false);
  const p = run.player;
  useEffect(() => {
    if (p?.conversation_id) setFolded(false);
  }, [p?.conversation_id]);
  useEffect(() => { setMessage(''); }, [c.me?.chatting_with ?? c.contact]);
  const me = c.me;
  if (!p || !me) return null;
  const chat = p.conversation_id;
  const partner = me.chatting_with ?? c.contact;
  const other = run.agents.find(a => a.agent_id === partner);
  const waiting = p.last_speaker_id === me.agent_id;
  const paused = !c.enabled || c.pending;
  const canSpeak = Boolean(other && !paused && !p.speaking && !p.ended &&
    (chat || p.nearby.includes(partner)));
  const seconds = Math.max(0, Math.ceil(((p.locked_until_ms ?? 0) - run.sim_time_ms) / 1000));
  const lines = events.filter(e => e.type === 'MessageDelivered' &&
    (chat ? e.payload.conversation_id === chat :
      (e.payload.from_agent_id === me.agent_id && e.payload.to_agent_id === partner) ||
      (e.payload.to_agent_id === me.agent_id && e.payload.from_agent_id === partner))).slice(-4);
  const settings = run.object_settings;
  const objects = run.world_objects ?? [];
  const held = objects.filter(o => o.holder_id === me.agent_id);
  const close = objects.filter(o => p.pickup.includes(o.object_id));
  const activities = run.activities?.filter(a => {
    const loc = run.locations.find(l => l.location_id === a.location_id);
    return loc?.is_open && (loc.location_id === me.location_id || (me.arena_id && loc.arena_id === me.arena_id))
      && a.starts_at_ms <= run.sim_time_ms && run.sim_time_ms < a.ends_at_ms;
  }) ?? [];

  async function talk(text: string, end = false) {
    if (!p || !text.trim() || !canSpeak) return;
    if (await c.send({ action: 'TALK', target: partner, conversation_id: p.conversation_id,
      message: text.trim().slice(0, p.message_limit), end_conversation: end })) setMessage('');
  }

  return <section className="player-panel" aria-label="玩家操作" data-testid="player-panel">
    <header>
      <button onClick={focus} title="定位并跟随玩家">◎ {me.name}</button>
      <span>{chat ? (p.ended ? '道别中' : p.speaking ? '交谈中' : `回复剩余 ${seconds}s`)
        : me.action ? '行走中' : me.location_name || '校园内'}</span>
      <button onClick={() => setFolded(!folded)}>{folded ? '展开' : '收起'}</button>
      <button onClick={() => c.setWatching(true)}>旁观</button>
    </header>
    {!folded && <>
      <nav>{(['chat', 'bag', 'act'] as const).map((t, i) =>
        <button key={t} aria-pressed={c.tab === t} onClick={() => c.setTab(t)}>
          {['附近与对话', `物品 · ${held.length}`, '活动'][i]}</button>)}</nav>
      <div className="player-body">
        {c.tab === 'chat' && <>
          {!chat && <div className="player-row">{p.nearby.length ? p.nearby.map(id =>
            <button key={id} aria-pressed={partner === id} onClick={() => { c.select(id); setMessage(''); }}>
              {run.agents.find(a => a.agent_id === id)?.name}</button>) : '点击地面行走，靠近停下的同学再交谈。'}</div>}
          {other && <>
            <b>与 {other.name} 交谈</b>
            <div aria-live="polite">{lines.map(e =>
              <p key={e.event_id}><b>{e.payload.from_agent_id === me.agent_id ? '我' : other.name}　</b>
                {String(e.payload.message ?? '')}</p>)}</div>
            <div className="player-row">
              <input aria-label="对话内容" placeholder={waiting ? '等待回复…' : '输入消息或点选下方短句'}
                maxLength={p.message_limit} value={message} disabled={paused || p.ended} onChange={e => setMessage(e.target.value)} />
              <button className="primary" disabled={!canSpeak || waiting || !message.trim()}
                onClick={() => void talk(message)}>发送</button>
            </div>
            <div className="player-row">
              {['你好！', '接下来去哪？', '你叫什么名字？'].map(t =>
                <button key={t} disabled={!canSpeak || waiting} onClick={() => void talk(t)}>{t}</button>)}
              {chat && <button disabled={!canSpeak} onClick={() => void talk('再见，下次聊！', true)}>结束交谈</button>}
            </div>
          </>}
        </>}
        {c.tab === 'bag' && (!settings?.enabled ? '此实验未启用世界物体。' : <>
          <b>身边 · {close.length}</b>
          {close.map(o => <div className="player-row" key={o.object_id}><span title={o.description}>{o.name}</span>
            <button disabled={paused || p.busy || !!chat || !settings.allow_agent_pickup} onClick={() => void c.send({
              action: 'PICK_UP', target: o.object_id, object_version: o.version })}>拾取</button></div>)}
          <b>随身 · {held.length}</b>
          {held.map(o => <div className="player-row" key={o.object_id}><span title={o.description}>{o.name}</span>
            {[false, ...(settings.allow_agent_hiding ? [true] : [])].map(hide =>
              <button key={String(hide)} disabled={paused || p.busy || !!chat} onClick={() => void c.send({
                action: 'PLACE', target: o.object_id, object_version: o.version, hide })}>{hide ? '藏在脚下' : '放下'}</button>)}
          </div>)}
          {settings.allow_user_placement && <details>
            <summary>在脚下新建物体</summary>
            <input placeholder="物体名称" aria-label="物体名称" maxLength={40} value={name} onChange={e => setName(e.target.value)} />
            <input placeholder="描述，例如一封写着日期的信" aria-label="物体描述" maxLength={240} value={description}
              onChange={e => setDescription(e.target.value)} />
            <div className="player-row">
              <label><input type="checkbox" checked={room} onChange={e => setRoom(e.target.checked)} />仅本房间可见</label>
              <button className="primary" disabled={paused || p.busy || !!chat || !name.trim()}
                onClick={async () => {
                  if (await c.send({ action: 'CREATE', new_object: {
                    name, description, portable: true, visibility: room ? 'room' : 'public',
                  } })) { setName(''); setDescription(''); }
                }}>放置</button>
            </div>
          </details>}
        </>)}
        {c.tab === 'act' && <>
          {me.location_id && <input placeholder="在此地点留言（可选）" aria-label="地点留言" value={note} maxLength={120}
            onChange={e => setNote(e.target.value)} />}
          <button disabled={paused || !!chat || !!me.action} onClick={async () => {
            if (await c.send({ action: 'WAIT', duration_ms: 10000,
              ...(me.location_id && note.trim() ? { location_note: note.trim() } : {}) })) setNote('');
          }}>原地停留 10 秒</button>
          {activities.map(a => <button key={a.activity_id} disabled={paused || !!chat || !!me.action}
            onClick={() => void c.send({ action: 'JOIN_ACTIVITY', target: a.activity_id })}>参加 {a.name}</button>)}
          {!activities.length && <p>附近暂无进行中的活动。</p>}
        </>}
      </div>
      <footer role="status">{!c.enabled ? '等待运行与连接恢复' : c.pending ? '等待确认…' :
        c.hint || (chat ? '结束交谈后可继续移动' : '点地面行走 · 点角色交谈 · 拖动查看地图')}</footer>
    </>}
  </section>;
}
