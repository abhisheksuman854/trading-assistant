import { useEffect } from 'react';
import { useUserPreferencesStore } from '../stores/useUserPreferencesStore';

export function useTheme() {
  const theme = useUserPreferencesStore((s) => s.theme);
  const setTheme = useUserPreferencesStore((s) => s.setTheme);
  const toggleTheme = useUserPreferencesStore((s) => s.toggleTheme);

  useEffect(() => {
    const root = document.documentElement;
    root.classList.remove('dark', 'light');
    root.classList.add(theme);
    root.setAttribute('data-theme', theme);
  }, [theme]);

  return { theme, setTheme, toggleTheme };
}
