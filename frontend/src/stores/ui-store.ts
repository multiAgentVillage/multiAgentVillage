import { create } from 'zustand';

interface UiState {
  selectedRunId: string | undefined;
  selectedAgentId: string | undefined;
  selectRun: (runId: string) => void;
  selectAgent: (agentId: string) => void;
  showConnectionDetails: boolean;
  toggleConnectionDetails: () => void;
  followSelectedAgent: boolean;
  setFollowSelectedAgent: (value: boolean) => void;
  toggleFollowSelectedAgent: () => void;
  showMapLabels: boolean;
  toggleShowMapLabels: () => void;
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
  selectRun: (selectedRunId) => set({
    selectedRunId,
    selectedAgentId: undefined,
    followSelectedAgent: false,
  }),
  selectAgent: (selectedAgentId) => set({ selectedAgentId }),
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
  mapExpanded: false,
  setMapExpanded: (mapExpanded) => set({ mapExpanded }),
  toggleMapExpanded: () =>
    set((state) => ({ mapExpanded: !state.mapExpanded })),
  previewBubblesEnabled: false,
  togglePreviewBubbles: () =>
    set((state) => ({ previewBubblesEnabled: !state.previewBubblesEnabled })),
}));
