import React, { useMemo, useState } from "react";
import { Badge, Button } from "@rakuensoftware/smoothgui";

export interface LogViewerProps {
  title?: string;
  logs: string;
  redacted?: boolean;
  onRefresh?: () => void;
}

/** Monospace filterable log viewer with explicit redaction notice (ADR-0005). */
export function LogViewer({
  title = "Logs",
  logs,
  redacted = true,
  onRefresh,
}: LogViewerProps): React.JSX.Element {
  const [filter, setFilter] = useState("");
  const [paused, setPaused] = useState(false);

  const filtered = useMemo(() => {
    if (!filter.trim()) {
      return logs;
    }
    const needle = filter.toLowerCase();
    return logs
      .split("\n")
      .filter((line) => line.toLowerCase().includes(needle))
      .join("\n");
  }, [logs, filter]);

  const copyLogs = async (): Promise<void> => {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(filtered);
    }
  };

  return (
    <div className="sg-stack">
      <div className="sg-actions">
        <strong>{title}</strong>
        {redacted && <Badge label="Secrets redacted" variant="info" />}
        <input
          className="sg-input"
          style={{ maxWidth: 220 }}
          placeholder="Filter lines..."
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          aria-label="Filter log lines"
        />
        <Button size="sm" onClick={() => setPaused((p) => !p)}>
          {paused ? "Resume" : "Pause"}
        </Button>
        <Button size="sm" onClick={() => void copyLogs()}>
          Copy
        </Button>
        {onRefresh && !paused && (
          <Button size="sm" onClick={onRefresh}>
            Refresh
          </Button>
        )}
      </div>
      <pre className="sg-log-pre">{filtered || "(no log output)"}</pre>
    </div>
  );
}
