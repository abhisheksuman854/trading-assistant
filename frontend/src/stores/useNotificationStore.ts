import { create } from 'zustand';

export type NotificationKind = 'info' | 'success' | 'warning' | 'error';

export interface AppNotification {
  readonly id: string;
  readonly kind: NotificationKind;
  readonly message: string;
  readonly createdAtMs: number;
}

export interface NotificationState {
  notifications: readonly AppNotification[];
  pushNotification: (kind: NotificationKind, message: string) => string;
  dismissNotification: (id: string) => void;
  clearNotifications: () => void;
}

let seq = 0;

export const useNotificationStore = create<NotificationState>((set) => ({
  notifications: [],
  pushNotification: (kind, message) => {
    const id = `notif-${++seq}`;
    const item: AppNotification = { id, kind, message, createdAtMs: Date.now() };
    set((s) => ({ notifications: [...s.notifications, item] }));
    return id;
  },
  dismissNotification: (id) =>
    set((s) => ({
      notifications: s.notifications.filter((n) => n.id !== id),
    })),
  clearNotifications: () => set({ notifications: [] }),
}));
