import React, { useEffect, useRef, useState } from "react";
import { Badge, Button, Drawer, EmptyState } from "@rakuensoftware/smoothgui";
import { api, OperationItem } from "../api";
import { LogViewer } from "./LogViewer";

export interface OperationCenterDrawerProps {
  open: boolean;
  onToggle: () => void;
  operations: OperationItem[];
  mutationsEnabled: boolean;
  onRefresh: () => void;
  returnFocusRef?: React.RefObject<HTMLElement | null>;
}

function opBadgeVariant(state: OperationItem["state"]): "running" | "success" | "error" | "warning" | "neutral" {
  if (state === "running" || state === "queued") return "running";
  if (state === "succeeded") return "success";
  if (state === "failed") return "error";
  if (state === "cancelling") return "warning";
  return "neutral";
}

/** Persistent Operation Center built on SmoothGUI Drawer + Badge (ADR-0005). */
export function OperationCenterDrawer({
  open,
  onToggle,
  operations,
  mutationsEnabled,
  onRefresh,
  returnFocusRef,
}: OperationCenterDrawerProps): React.JSX.Element {
  const [selectedLogs, setSelectedLogs] = useState<{ id: string; text: string; streaming: boolean } | null>(null);
  const streamRef = useRef<EventSource | null>(null);
  const wasOpenRef = useRef(false);
  const activeCount = operations.filter((o) => o.state === "running" || o.state === "queued").length;

  const closeStream = (): void => {
    if (streamRef.current) {
      streamRef.current.close();
      streamRef.current = null;
    }
  };

  useEffect(() => {
    if (!open) {
      closeStream();
      if (wasOpenRef.current && returnFocusRef?.current) {
        const target =
          returnFocusRef.current.tagName === "BUTTON"
            ? returnFocusRef.current
            : returnFocusRef.current.querySelector<HTMLElement>("button, [tabindex]");
        target?.focus();
      }
      wasOpenRef.current = false;
      return;
    }

    wasOpenRef.current = true;
    const onKeyDown = (ev: KeyboardEvent): void => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        onToggle();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      closeStream();
    };
  }, [open, onToggle, returnFocusRef]);

  const inspectLogs = async (op: OperationItem): Promise<void> => {
    closeStream();
    const res = await api.operationLogs(op.id);
    const isLive = op.state === "running" || op.state === "queued";
    setSelectedLogs({ id: op.id, text: res.logs, streaming: isLive && typeof EventSource !== "undefined" });
    if (isLive && typeof EventSource !== "undefined") {
      try {
        const es = new EventSource(
          `/api/v1/operations/${encodeURIComponent(op.id)}/logs?stream=1&ticks=60&interval=2`
        );
        streamRef.current = es;
        es.addEventListener("log", (ev: Event) => {
          try {
            const parsed = JSON.parse((ev as MessageEvent<string>).data) as { logs?: string };
            if (typeof parsed.logs === "string") {
              setSelectedLogs({ id: op.id, text: parsed.logs, streaming: true });
            }
          } catch {
            // Keep existing buffer if frame cannot be parsed
          }
        });
        es.addEventListener("done", () => {
          es.close();
          if (streamRef.current === es) {
            streamRef.current = null;
          }
          setSelectedLogs((prev) => (prev && prev.id === op.id ? { ...prev, streaming: false } : prev));
        });
        es.onerror = () => {
          es.close();
          if (streamRef.current === es) {
            streamRef.current = null;
          }
          setSelectedLogs((prev) => (prev && prev.id === op.id ? { ...prev, streaming: false } : prev));
        };
      } catch {
        setSelectedLogs({ id: op.id, text: res.logs, streaming: false });
      }
    }
  };

  const cancelOp = async (opId: string): Promise<void> => {
    await api.cancelOperation(opId);
    onRefresh();
  };

  const retryOp = async (opId: string): Promise<void> => {
    await api.retryOperation(opId);
    onRefresh();
  };

  return (
    <Drawer
      open={open}
      onToggle={onToggle}
      title="Operations"
      closedLabel="Operations"
      badge={activeCount > 0 ? activeCount : operations.length}
      width={420}
    >
      <div className="sg-stack" role="region" aria-label="Operation Center">
        {operations.length === 0 ? (
          <EmptyState
            message="No operations recorded. Downloads, conversions, and managed tasks appear here and persist across reloads."
          />
        ) : (
          operations.map((op) => (
            <div key={op.id} className="sg-card">
              <div className="sg-actions" style={{ justifyContent: "space-between" }}>
                <strong>
                  {op.kind} · <span className="sg-mono">{op.target_id || op.id}</span>
                </strong>
                <Badge label={op.state} variant={opBadgeVariant(op.state)} />
              </div>
              <div className="sg-muted">{op.progress_message || op.id}</div>
              {op.error_summary && <div className="sg-banner error">{op.error_summary}</div>}
              <div className="sg-actions">
                <Button size="sm" onClick={() => void inspectLogs(op)}>
                  Logs
                </Button>
                {(op.state === "running" || op.state === "queued") && (
                  <Button
                    size="sm"
                    variant="danger"
                    disabled={!mutationsEnabled}
                    onClick={() => void cancelOp(op.id)}
                  >
                    Cancel
                  </Button>
                )}
                {(op.state === "failed" || op.state === "cancelled") && (
                  <Button
                    size="sm"
                    disabled={!mutationsEnabled}
                    onClick={() => void retryOp(op.id)}
                  >
                    Retry
                  </Button>
                )}
              </div>
            </div>
          ))
        )}
        {selectedLogs && (
          <LogViewer
            title={`Operation ${selectedLogs.id}${selectedLogs.streaming ? " (live SSE)" : ""}`}
            logs={selectedLogs.text}
            redacted
            onRefresh={() => {
              const target = operations.find((o) => o.id === selectedLogs.id);
              if (target) {
                void inspectLogs(target);
              } else {
                void api
                  .operationLogs(selectedLogs.id)
                  .then((r) => setSelectedLogs({ id: selectedLogs.id, text: r.logs, streaming: false }));
              }
            }}
          />
        )}
      </div>
    </Drawer>
  );
}
