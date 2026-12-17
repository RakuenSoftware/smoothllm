import React, { useState } from "react";
import { Badge, Button, Drawer, EmptyState } from "@rakuensoftware/smoothgui";
import { api, OperationItem } from "../api";
import { LogViewer } from "./LogViewer";

export interface OperationCenterDrawerProps {
  open: boolean;
  onToggle: () => void;
  operations: OperationItem[];
  mutationsEnabled: boolean;
  onRefresh: () => void;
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
}: OperationCenterDrawerProps): React.JSX.Element {
  const [selectedLogs, setSelectedLogs] = useState<{ id: string; text: string } | null>(null);
  const activeCount = operations.filter((o) => o.state === "running" || o.state === "queued").length;

  const inspectLogs = async (opId: string): Promise<void> => {
    const res = await api.operationLogs(opId);
    setSelectedLogs({ id: opId, text: res.logs });
  };

  const cancelOp = async (opId: string): Promise<void> => {
    await api.cancelOperation(opId);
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
      <div className="sg-stack">
        {operations.length === 0 ? (
          <EmptyState
            title="No operations recorded"
            description="Downloads, conversions, and managed tasks appear here and persist across reloads."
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
                <Button size="sm" onClick={() => void inspectLogs(op.id)}>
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
              </div>
            </div>
          ))
        )}
        {selectedLogs && (
          <LogViewer
            title={`Operation ${selectedLogs.id}`}
            logs={selectedLogs.text}
            redacted
            onRefresh={() => void inspectLogs(selectedLogs.id)}
          />
        )}
      </div>
    </Drawer>
  );
}
