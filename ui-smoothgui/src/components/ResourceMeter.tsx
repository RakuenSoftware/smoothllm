import React from "react";

export interface ResourceMeterProps {
  label: string;
  totalBytes: number | null;
  usedBytes: number | null;
  reservedBytes?: number;
}

function fmtGiB(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) {
    return "unknown";
  }
  return `${(bytes / (1024 ** 3)).toFixed(1)} GiB`;
}

/** Accessible segmented capacity bar (non-color-only text legend, honest about unknown telemetry). */
export function ResourceMeter({
  label,
  totalBytes,
  usedBytes,
  reservedBytes = 0,
}: ResourceMeterProps): React.JSX.Element {
  if (totalBytes === null || totalBytes <= 0) {
    return (
      <div className="sg-meter">
        <div className="sg-meter-legend">
          <strong>{label}</strong>
          <span>Telemetry unavailable (unknown capacity)</span>
        </div>
      </div>
    );
  }
  const usedForBar = Math.max(0, usedBytes ?? 0);
  const usedPct = Math.min(100, (usedForBar / totalBytes) * 100);
  const resPct = Math.min(100 - usedPct, (Math.max(0, reservedBytes) / totalBytes) * 100);
  const freeBytes = usedBytes === null ? null : Math.max(0, totalBytes - usedForBar - reservedBytes);

  return (
    <div
      className="sg-meter"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={totalBytes}
      aria-valuenow={usedForBar + reservedBytes}
    >
      <div className="sg-meter-legend">
        <strong>{label}</strong>
        <span>
          Observed: {fmtGiB(usedBytes)} | Reserved: {fmtGiB(reservedBytes)} | Free: {fmtGiB(freeBytes)} /{" "}
          {fmtGiB(totalBytes)} ({Math.round(usedPct + resPct)}%)
        </span>
      </div>
      <div className="sg-meter-track">
        <div className="sg-meter-seg-used" style={{ width: `${usedPct}%` }} />
        <div className="sg-meter-seg-reserved" style={{ width: `${resPct}%` }} />
      </div>
    </div>
  );
}
