/**
 * Lightweight First-Party Non-PII Event Tracker for ConvertOS
 * Uses sendBeacon / keepalive fetch to record section views & UI transfer events.
 */

export function trackEvent(eventType, details = {}) {
  try {
    const payload = JSON.stringify({
      eventType,
      section: details.section || 'portal',
      operation: details.operation || '',
      format: details.format || '',
      country: details.country || '',
      meta: details.meta || undefined,
    });

    if (navigator.sendBeacon) {
      const blob = new Blob([payload], { type: 'application/json' });
      if (navigator.sendBeacon('/api/analytics/event', blob)) {
        return;
      }
    }

    fetch('/api/analytics/event', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: payload,
      keepalive: true,
    }).catch(() => {});
  } catch {
    // Telemetry must never disrupt user workflows
  }
}
