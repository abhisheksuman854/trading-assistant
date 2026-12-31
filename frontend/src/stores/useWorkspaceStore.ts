import { create } from 'zustand';
import type { TabId, WorkspaceId } from '../types';

export type WorkspaceMode = 'AUTO' | 'LIVE_MARKET' | 'HISTORICAL_EOD';

export interface WorkspaceState {
  activeWorkspace: WorkspaceId;
  activeTab: TabId;
  workspaceMode: WorkspaceMode;
  sidebarOpen: boolean;
  setActiveTab: (tab: TabId, workspace?: WorkspaceId) => void;
  setWorkspaceMode: (mode: WorkspaceMode) => void;
  setSidebarOpen: (open: boolean) => void;
}

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  activeWorkspace: 'overview',
  activeTab: 'intelligence',
  workspaceMode: 'AUTO',
  sidebarOpen: false,
  setActiveTab: (activeTab, workspace) =>
    set((s) => ({
      activeTab,
      activeWorkspace: workspace ?? s.activeWorkspace,
    })),
  setWorkspaceMode: (workspaceMode) => set({ workspaceMode }),
  setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
}));
