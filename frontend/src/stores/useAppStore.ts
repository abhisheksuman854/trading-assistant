import { create } from 'zustand';
import { marketDataApi } from '../services/api/endpoints/marketDataApi';
import type { AsyncStatus, HealthResponse, ScanResponse } from '../types';

export type OwnerAuthStatus = 'required' | 'authorized' | 'invalid' | 'expired' | 'remote_readonly';

export interface AppState {
  health: HealthResponse | null;
  healthStatus: AsyncStatus;
  healthError: string | null;
  scan: ScanResponse | null;
  scanStatus: AsyncStatus;
  scanError: string | null;
  ownerAuthStatus: OwnerAuthStatus;
  orderExecutionEnabled: false;
  fetchHealth: (signal?: AbortSignal) => Promise<HealthResponse | null>;
  fetchScan: (signal?: AbortSignal) => Promise<ScanResponse | null>;
  setOwnerAuthStatus: (status: OwnerAuthStatus) => void;
}

export const useAppStore = create<AppState>((set) => ({
  health: null,
  healthStatus: 'idle',
  healthError: null,
  scan: null,
  scanStatus: 'idle',
  scanError: null,
  ownerAuthStatus: 'required',
  orderExecutionEnabled: false,

  fetchHealth: async (signal) => {
    set({ healthStatus: 'loading', healthError: null });
    try {
      const health = await marketDataApi.getHealth(signal);
      set({ health, healthStatus: 'success', healthError: null });
      return health;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to fetch runtime health.';
      set({ healthStatus: 'error', healthError: msg });
      return null;
    }
  },

  fetchScan: async (signal) => {
    set({ scanStatus: 'loading', scanError: null });
    try {
      const scan = await marketDataApi.getScan(signal);
      set({ scan, scanStatus: 'success', scanError: null });
      return scan;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to fetch market scan.';
      set({ scanStatus: 'error', scanError: msg });
      return null;
    }
  },

  setOwnerAuthStatus: (ownerAuthStatus) => set({ ownerAuthStatus }),
}));
