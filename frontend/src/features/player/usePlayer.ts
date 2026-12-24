import { useEffect, useRef, useState } from 'react';
import { getCommand, jsonRequest, type CommandReceipt, type RunState } from '../../api/simulation';
import { newRequestId } from '../workbench/event-state';
import { intentBody, playerEnabled, rejection, type Intent } from './controls';

export function usePlayer(run: RunState, connected: boolean, replay: boolean) {
  const [watching, setWatching] = useState(false);
  const [pending, setPending] = useState(false);
  const [hint, setHint] = useState('');
  const [contact, setContact] = useState('');
  const [tab, setTab] = useState<'chat' | 'bag' | 'act'>('chat');
  const flight = useRef<AbortController | null>(null);
  const me = run.agents.find(a => a.tier === 'player' && a.agent_id === run.player?.agent_id);
  const active = !replay && !watching && Boolean(me);
  const enabled = active && playerEnabled(run, connected, replay);
  const chat = run.player?.conversation_id;
  useEffect(() => {
    setWatching(false);
    setContact('');
    setHint('');
    setTab('chat');
  }, [run.run_id, replay]);
  useEffect(() => {
    if (chat) { setTab('chat'); setHint(''); }
  }, [chat]);
  useEffect(() => () => {
    flight.current?.abort();
    flight.current = null;
  }, [run.run_id, replay]);
  useEffect(() => { setPending(false); }, [run.run_id, replay]);

  async function send(intent: Intent) {
    if (!enabled || flight.current) return false;
    const ctrl = new AbortController();
    flight.current = ctrl;
    setPending(true);
    setHint('');
    try {
      const body = intentBody(run, newRequestId(), intent);
      let receipt = await jsonRequest<CommandReceipt>(`/runs/${encodeURIComponent(run.run_id)}/player-actions`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: ctrl.signal, body: JSON.stringify(body),
      });
      for (let n = 0; n < 24 && !['applied', 'rejected'].includes(receipt.status); n++) {
        await new Promise(resolve => setTimeout(resolve, 350));
        receipt = await getCommand(run.run_id, receipt.command_id, ctrl.signal);
      }
      if (ctrl.signal.aborted) return false;
      if (receipt.status === 'applied') return true;
      setHint(receipt.status === 'rejected' ? rejection(receipt.reason) : '指令仍在排队，请等待状态更新');
    } catch (err) {
      if (!ctrl.signal.aborted) setHint(err instanceof Error ? err.message : '发送失败，请检查连接');
    } finally {
      if (flight.current === ctrl) { flight.current = null; setPending(false); }
    }
    return false;
  }

  function walk(x: number, y: number) {
    if (chat) { setHint('请先结束交谈'); return; }
    void send({ action: 'MOVE', target_tile: [x, y] });
  }

  function select(id: string) {
    setTab('chat');
    if (me?.agent_id === id || chat) return;
    setContact(id);
    setHint(run.player?.nearby.includes(id) ? '' : '请先走到对方附近，等对方停下再交谈');
  }

  return { me, active, enabled, pending, hint, contact, tab, setTab, setWatching, send, walk, select };
}
