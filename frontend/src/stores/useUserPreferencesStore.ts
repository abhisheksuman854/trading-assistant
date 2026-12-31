import { create } from 'zustand';
import type { ThemeMode, UxMode } from '../types';

const THEME_STORAGE_KEY = 'tradelens_theme';
const UX_MODE_STORAGE_KEY = 'tradelens_ux_mode';

function readStoredTheme(): ThemeMode {
  if (typeof window === 'undefined') return 'dark';
  try {
    return window.localStorage.getItem(THEME_STORAGE_KEY) === 'light' ? 'light' : 'dark';
  } catch {
    return 'dark';
  }
}

function readStoredUxMode(): UxMode {
  if (typeof window === 'undefined') return 'beginner';
  try {
    return window.localStorage.getItem(UX_MODE_STORAGE_KEY) === 'advanced' ? 'advanced' : 'beginner';
  } catch {
    return 'beginner';
  }
}

export interface UserPreferencesState {
  theme: ThemeMode;
  uxMode: UxMode;
  setTheme: (theme: ThemeMode) => void;
  toggleTheme: () => void;
  setUxMode: (mode: UxMode) => void;
}

export const useUserPreferencesStore = create<UserPreferencesState>((set) => ({
  theme: readStoredTheme(),
  uxMode: readStoredUxMode(),
  setTheme: (theme) => {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore storage quota/privacy-mode errors.
    }
    set({ theme });
  },
  toggleTheme: () =>
    set((s) => {
      const next: ThemeMode = s.theme === 'dark' ? 'light' : 'dark';
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, next);
      } catch {
        // Ignore storage errors.
      }
      return { theme: next };
    }),
  setUxMode: (uxMode) => {
    try {
      window.localStorage.setItem(UX_MODE_STORAGE_KEY, uxMode);
    } catch {
      // Ignore storage errors.
    }
    set({ uxMode });
  },
}));
