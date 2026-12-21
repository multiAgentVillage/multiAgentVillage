import { create } from 'zustand';

export type WorkbenchMode = 'live' | 'replay';

interface UiState {
  selectedRunId: string | undefined;
  selectedAgentId: string | undefined;
  workbenchMode: WorkbenchMode;
  selectRun: (runId: string | undefined) => void;
  openRun: (runId: string, mode?: WorkbenchMode) => void;
  setWorkbenchMode: (mode: WorkbenchMode) => void;
  selectAgent: (agentId: string | undefined) => void;
  focusRequestSeq: number;
  focusAndFollowAgent: (agentId: string) => void;
  showConnectionDetails: boolean;
  toggleConnectionDetails: () => void;
  followSelectedAgent: boolean;
  setFollowSelectedAgent: (value: boolean) => void;
  toggleFollowSelectedAgent: () => void;
  showMapLabels: boolean;
  toggleShowMapLabels: () => void;
  showAllNameplates: boolean;
  toggleShowAllNameplates: () => void;
  mapExpanded: boolean;
  setMapExpanded: (value: boolean) => void;
  toggleMapExpanded: () => void;
  previewBubblesEnabled: boolean;
  togglePreviewBubbles: () => void;
}

/** Store UI choices only. Server data belongs to TanStack Query. */
export const useUiStore = create<UiState>((set) => ({
  selectedRunId: undefined,
  selectedAgentId: undefined,
  workbenchMode: 'live',
  selectRun: (selectedRunId) => set({
    selectedRunId,
    selectedAgentId: undefined,
    followSelectedAgent: false,
    workbenchMode: 'live',
  }),
  openRun: (selectedRunId, mode = 'live') => set((state) => ({
    selectedRunId,
    selectedAgentId: state.selectedRunId === selectedRunId ? state.selectedAgentId : undefined,
    followSelectedAgent: state.selectedRunId === selectedRunId ? state.followSelectedAgent : false,
    workbenchMode: mode,
  })),
  setWorkbenchMode: (workbenchMode) => set({ workbenchMode }),
  selectAgent: (selectedAgentId) => set((state) => ({
    selectedAgentId,
    followSelectedAgent: !!selectedAgentId && state.selectedAgentId === selectedAgentId && state.followSelectedAgent,
  })),
  focusRequestSeq: 0,
  focusAndFollowAgent: (selectedAgentId) => set((state) => ({
    selectedAgentId,
    followSelectedAgent: true,
    focusRequestSeq: state.focusRequestSeq + 1,
  })),
  showConnectionDetails: false,
  toggleConnectionDetails: () =>
    set((state) => ({ showConnectionDetails: !state.showConnectionDetails })),
  followSelectedAgent: false,
  setFollowSelectedAgent: (followSelectedAgent) => set({ followSelectedAgent }),
  toggleFollowSelectedAgent: () =>
    set((state) => ({ followSelectedAgent: !state.followSelectedAgent })),
  showMapLabels: true,
  toggleShowMapLabels: () =>
    set((state) => ({ showMapLabels: !state.showMapLabels })),
  showAllNameplates: false,
  toggleShowAllNameplates: () =>
    set((state) => ({ showAllNameplates: !state.showAllNameplates })),
  mapExpanded: false,
  setMapExpanded: (mapExpanded) => set({ mapExpanded }),
  toggleMapExpanded: () =>
    set((state) => ({ mapExpanded: !state.mapExpanded })),
  previewBubblesEnabled: false,
  togglePreviewBubbles: () =>
    set((state) => ({ previewBubblesEnabled: !state.previewBubblesEnabled })),
}));
