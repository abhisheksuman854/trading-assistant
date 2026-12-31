import { create } from 'zustand';
import type { TabId, WorkspaceId } from '../types';

export interface WorkspaceState {
  activeWorkspace: WorkspaceId;
  activeTab: TabId;
  sidebarOpen: boolean;
  setActiveTab: (tab: TabId, workspace?: WorkspaceId) => void;
  setSidebarOpen: (open: boolean) => void;
}

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  activeWorkspace: 'overview',
  activeTab: 'intelligence',
  sidebarOpen: false,
  setActiveTab: (activeTab, workspace) =>
    set((s) => ({
      activeTab,
      activeWorkspace: workspace ?? s.activeWorkspace,
    })),
  setSidebarOpen: (sidebarOpen) => set({ sidebarOpen }),
}));
