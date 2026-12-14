import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useState } from 'react';
import { getRunState, listEvents } from '../../api/simulation';
import { appendContiguousEvents } from './event-state';
import type { EventFeed } from './event-state';

export function useEventFeed(runId: string, enabled = true) {
  const client = useQueryClient();
  const queryKey = ['events', runId];
  return useQuery({
    queryKey,
    enabled,
    queryFn: async ({ signal }) => {
      let feed = client.getQueryData<EventFeed>(['events', runId]) ?? { items: [], lastSeq: 0 };
      // Bound each catch-up task; periodic refetch resumes from this verified cursor.
      for (let pageCount = 0; pageCount < 10; pageCount += 1) {
        const page = await listEvents(runId, feed.lastSeq, signal);
        const previousSeq = feed.lastSeq;
        feed = appendContiguousEvents(feed, page.items, runId);
        if (!page.has_more) break;
        if (previousSeq === feed.lastSeq) throw new Error('事件补拉未取得进展，请稍后重试。');
      }
      return feed;
    },
    refetchInterval: 2_000,
    refetchIntervalInBackground: true,
    refetchOnWindowFocus: true,
    refetchOnReconnect: false,
    retry: 1,
    staleTime: 0,
  });
}

export type ConnectionState = 'connecting' | 'connected' | 'reconnecting' | 'offline';
const WS_COALESCE_MS = 300;

/** WebSocket messages only wake REST catch-up; no event or seq is trusted here. */
export function useRunUpdates(runId: string, enabled = true) {
  const client = useQueryClient();
  const [connection, setConnection] = useState<ConnectionState>('connecting');
  const refreshWorld = useCallback(() => client.fetchQuery({
    queryKey: ['run', runId], queryFn: ({ signal }) => getRunState(runId, signal), staleTime: 0, retry: false,
  }), [client, runId]);
  const catchUp = useCallback(async () => {
    await refreshWorld();
    await client.invalidateQueries({ queryKey: ['events', runId] });
  }, [client, refreshWorld, runId]);

  useEffect(() => {
    if (!enabled) {
      setConnection('connecting');
      return;
    }
    let disposed = false;
    let socket: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let coalesceTimer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    const clearCoalesce = () => {
      if (coalesceTimer !== undefined) {
        clearTimeout(coalesceTimer);
        coalesceTimer = undefined;
      }
    };
    const connect = () => {
      if (disposed) return;
      clearCoalesce();
      if (!navigator.onLine) {
        setConnection('offline');
        return;
      }
      setConnection(failures ? 'reconnecting' : 'connecting');
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const activeSocket = new WebSocket(`${protocol}//${window.location.host}/ws/runs/${encodeURIComponent(runId)}/updates`);
      socket = activeSocket;
      const current = () => !disposed && socket === activeSocket
        && activeSocket.readyState === WebSocket.OPEN && navigator.onLine;
      let synchronized = false;
      activeSocket.onopen = () => {
        void refreshWorld().then(() => {
          if (!current()) return;
          failures = 0;
          synchronized = true;
          // Enable event polling only after authoritative state has been sampled.
          setConnection('connected');
          void client.invalidateQueries({ queryKey: ['events', runId] });
        }).catch(() => { if (current()) activeSocket.close(); });
      };
      activeSocket.onmessage = () => {
        if (!current() || !synchronized || coalesceTimer !== undefined) return;
        coalesceTimer = setTimeout(() => {
          coalesceTimer = undefined;
          if (current() && synchronized) {
            void catchUp().catch(() => { if (current()) activeSocket.close(); });
          }
        }, WS_COALESCE_MS);
      };
      activeSocket.onerror = () => activeSocket.close();
      activeSocket.onclose = () => {
        clearCoalesce();
        if (disposed || socket !== activeSocket) return;
        setConnection(navigator.onLine ? 'reconnecting' : 'offline');
        failures += 1;
        if (navigator.onLine) retry = setTimeout(connect, Math.min(1_000 * 2 ** Math.min(failures - 1, 4), 15_000));
      };
    };
    const online = () => {
      clearTimeout(retry);
      clearCoalesce();
      const previous = socket;
      socket = undefined;
      previous?.close();
      connect();
    };
    const offline = () => {
      clearTimeout(retry);
      clearCoalesce();
      setConnection('offline');
      socket?.close();
    };
    connect();
    window.addEventListener('online', online);
    window.addEventListener('offline', offline);
    return () => {
      disposed = true;
      clearTimeout(retry);
      clearCoalesce();
      window.removeEventListener('online', online);
      window.removeEventListener('offline', offline);
      if (socket) {
        socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null;
        socket.close();
      }
    };
  }, [catchUp, client, enabled, refreshWorld, runId]);

  return connection;
}
