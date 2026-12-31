import { useNotificationStore } from '../../stores/useNotificationStore';
import { cn } from '../../utils/cn';
import { Button } from '../ui';

const KIND_CLASSES = {
  info: 'border-info/35 bg-info/10 text-info',
  success: 'border-positive/35 bg-positive/10 text-positive',
  warning: 'border-warning/35 bg-warning/10 text-warning',
  error: 'border-danger/35 bg-danger/10 text-danger',
} as const;

export function NotificationBar() {
  const notifications = useNotificationStore((s) => s.notifications);
  const dismissNotification = useNotificationStore((s) => s.dismissNotification);

  if (notifications.length === 0) return null;

  return (
    <div className="space-y-2" role="region" aria-label="Notifications">
      {notifications.map((n) => (
        <div
          key={n.id}
          role="status"
          className={cn(
            'flex items-center justify-between gap-3 rounded-lg border px-3 py-2 text-xs',
            KIND_CLASSES[n.kind],
          )}
        >
          <span>{n.message}</span>
          <Button
            variant="ghost"
            size="sm"
            aria-label={`Dismiss notification ${n.id}`}
            onClick={() => dismissNotification(n.id)}
          >
            Dismiss
          </Button>
        </div>
      ))}
    </div>
  );
}
