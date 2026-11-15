export const LOCAL_SESSIONS = [
  'tokyo',
  'london',
  'london_ny_overlap',
  'new_york',
  'off_hours',
] as const;

export type LocalSession = (typeof LOCAL_SESSIONS)[number];

const TOKYO_FORMATTER = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Asia/Tokyo',
  hourCycle: 'h23',
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
});

const LONDON_FORMATTER = new Intl.DateTimeFormat('en-US', {
  timeZone: 'Europe/London',
  hourCycle: 'h23',
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
});

const NEW_YORK_FORMATTER = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  hourCycle: 'h23',
  weekday: 'short',
  hour: '2-digit',
  minute: '2-digit',
});

const WEEKDAYS = new Set(['Mon', 'Tue', 'Wed', 'Thu', 'Fri']);

function isSessionOpen(
  date: Date,
  formatter: Intl.DateTimeFormat,
  startMinute: number,
  endMinute: number
): boolean {
  const parts = formatter.formatToParts(date);
  let weekday = '';
  let hour = 0;
  let minute = 0;

  for (const part of parts) {
    if (part.type === 'weekday') {
      weekday = part.value;
    } else if (part.type === 'hour') {
      hour = parseInt(part.value, 10);
    } else if (part.type === 'minute') {
      minute = parseInt(part.value, 10);
    }
  }

  if (!WEEKDAYS.has(weekday)) {
    return false;
  }

  const currentMinute = (hour % 24) * 60 + minute;
  return currentMinute >= startMinute && currentMinute < endMinute;
}

export function getLocalSession(timestampMs: number): LocalSession {
  if (!Number.isFinite(timestampMs)) {
    return 'off_hours';
  }

  const date = new Date(timestampMs);

  const londonOpen = isSessionOpen(date, LONDON_FORMATTER, 8 * 60, 16 * 60 + 30);
  const nyOpen = isSessionOpen(date, NEW_YORK_FORMATTER, 9 * 60 + 30, 16 * 60);

  if (londonOpen && nyOpen) {
    return 'london_ny_overlap';
  }
  if (londonOpen) {
    return 'london';
  }
  if (nyOpen) {
    return 'new_york';
  }

  const tokyoOpen = isSessionOpen(date, TOKYO_FORMATTER, 9 * 60, 15 * 60 + 30);
  if (tokyoOpen) {
    return 'tokyo';
  }

  return 'off_hours';
}
