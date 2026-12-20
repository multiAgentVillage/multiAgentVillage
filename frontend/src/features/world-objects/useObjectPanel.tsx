import { useEffect, useState } from 'react';
import type { MapPublicView } from '../../api/maps';
import type { RunState } from '../../api/simulation';
import { ObjectPanel } from './ObjectPanel';
import type { ObjectSelection } from './types';

export function useObjectPanel(run: RunState, info: MapPublicView | undefined, live: boolean) {
  const [panel, setPanel] = useState<ObjectSelection | null>(null);
  const [selecting, setSelecting] = useState(false);
  const active = Boolean(info && (run.object_settings?.enabled || run.world_objects?.length));
  const editable = Boolean(active && live && run.status === 'RUNNING'
    && run.object_settings?.enabled && run.object_settings.allow_user_placement);
  const picking = selecting && editable;
  useEffect(() => {
    if (!editable) setSelecting(false);
  }, [editable]);
  useEffect(() => {
    setPanel(null);
    setSelecting(false);
  }, [run.run_id, run.map_id]);

  return {
    picking,
    controls: active && info ? <ObjectPanel key={run.run_id} run={run} info={info} editable={editable}
      panel={panel} onPanel={setPanel} picking={picking} onPicking={setSelecting} /> : null,
    onObjectTile: active ? (x: number, y: number) => {
      setPanel({ tile: { x, y }, placing: picking });
      setSelecting(false);
    } : undefined,
  };
}
