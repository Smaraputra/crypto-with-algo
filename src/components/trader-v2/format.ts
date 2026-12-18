const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const;

export function formatUtcTime(ms: number | null, opts?: { seconds?: boolean }): string {
  if (ms === null || !Number.isFinite(ms)) return 'n/a';
  const d = new Date(ms);
  const h = String(d.getUTCHours()).padStart(2, '0');
  const m = String(d.getUTCMinutes()).padStart(2, '0');
  if (opts?.seconds) {
    const s = String(d.getUTCSeconds()).padStart(2, '0');
    return `${h}:${m}:${s} UTC`;
  }
  return `${h}:${m} UTC`;
}

export function formatUtcDateTime(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms)) return 'n/a';
  const d = new Date(ms);
  const month = MONTH_NAMES[d.getUTCMonth()];
  const day = d.getUTCDate();
  const h = String(d.getUTCHours()).padStart(2, '0');
  const m = String(d.getUTCMinutes()).padStart(2, '0');
  return `${month} ${day}, ${h}:${m} UTC`;
}

export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 60_000) return 'under 1m';

  const totalMinutes = Math.floor(ms / 60_000);
  if (totalMinutes < 60) {
    return `${totalMinutes}m`;
  }

  if (totalMinutes < 1440) {
    const hours = Math.floor(totalMinutes / 60);
    const minutes = totalMinutes % 60;
    if (minutes === 0) return `${hours}h`;
    return `${hours}h ${minutes}m`;
  }

  const days = Math.floor(totalMinutes / 1440);
  const remainingMinutes = totalMinutes % 1440;
  const hours = Math.floor(remainingMinutes / 60);
  if (hours === 0) return `${days}d`;
  return `${days}d ${hours}h`;
}

export function formatUsdt(v: number | null, opts?: { signed?: boolean }): string {
  if (v === null || !Number.isFinite(v)) return 'n/a';
  const rounded = Number(v.toFixed(2));
  const absFormatted = Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

  let sign = '';
  if (rounded === 0 || Object.is(rounded, -0)) {
    sign = '';
  } else if (v < 0) {
    sign = '-';
  } else if (opts?.signed) {
    sign = '+';
  }

  return `${sign}${absFormatted} USDT`;
}

export function formatPct(v: number | null, opts?: { signed?: boolean; digits?: number }): string {
  if (v === null || !Number.isFinite(v)) return 'n/a';
  const digits = opts?.digits ?? 2;
  const rounded = Number(v.toFixed(digits));
  const absFormatted = Math.abs(v).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });

  let sign = '';
  if (rounded === 0 || Object.is(rounded, -0)) {
    sign = '';
  } else if (v < 0) {
    sign = '-';
  } else if (opts?.signed) {
    sign = '+';
  }

  return `${sign}${absFormatted}%`;
}

export function formatPrice(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return 'n/a';
  if (v < 1) {
    return v.toLocaleString('en-US', {
      minimumFractionDigits: 4,
      maximumFractionDigits: 4,
    });
  }
  if (v < 100) {
    return v.toLocaleString('en-US', {
      minimumFractionDigits: 3,
      maximumFractionDigits: 3,
    });
  }
  return v.toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function directionClass(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return 'text-muted-foreground';
  const rounded = Number(v.toFixed(2));
  if (rounded === 0 || Object.is(rounded, -0)) return 'text-foreground';
  if (rounded > 0) return 'text-up';
  return 'text-down';
}
