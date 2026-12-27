import React from "react";
import { Badge, Disclosure, Field } from "@rakuensoftware/smoothgui";
import { AimeeNativePolicyInput } from "../api";

export interface AimeeNativeCheckboxProps {
  supported: boolean;
  adapterId: string | null;
  qualificationTier?: string;
  policy: AimeeNativePolicyInput;
  onChange: (next: AimeeNativePolicyInput) => void;
}

const UNSUPPORTED_HELP =
  "Aimee Native is currently supported for Gemma4 E2B/E4B/12B/26B, Qwen 3.8 27B, Qwen4 35B A3B, " +
  "Muse Glimmer 1.5 30B, NemoChonk Nano 95B, and Inkling 2 Mini; standard inference will run without native memory banks.";

/**
 * Single default-on "Enable Aimee Native" checkbox per ADR-0007 and M0-GUI-AUDIT §5.3.
 * Checked ON by default for supported models; disabled with plain-language explanation otherwise.
 * Power-user policy knobs live inside <Disclosure> (Advanced).
 */
export function AimeeNativeCheckbox({
  supported,
  adapterId,
  qualificationTier,
  policy,
  onChange,
}: AimeeNativeCheckboxProps): React.JSX.Element {
  return (
    <div className="sg-checkbox-card">
      <label className="sg-checkbox-row">
        <input
          type="checkbox"
          checked={supported ? policy.enabled : false}
          disabled={!supported}
          onChange={(e) => onChange({ ...policy, enabled: e.target.checked })}
        />
        <span>Enable Aimee Native (native memory &amp; CLI tool banks)</span>
        {supported && adapterId && <Badge label={adapterId} variant="success" />}
        {qualificationTier && supported && <Badge label={qualificationTier} variant="info" />}
      </label>

      {!supported ? (
        <div className="sg-muted">{UNSUPPORTED_HELP}</div>
      ) : (
        <div className="sg-muted">
          Automatically wires engine prefix/checkpoint caches, Slot 0/1/2 native banks, and{" "}
          <span className="sg-mono">smoothllm-aimee-native@*</span> lifecycle ordering.
        </div>
      )}

      {supported && policy.enabled && (
        <Disclosure summary="Advanced Aimee Native options">
          <div className="sg-form-grid">
            <Field label="Memory Store (--store)">
              <select
                className="sg-select"
                value={policy.store ?? "all"}
                onChange={(e) =>
                  onChange({ ...policy, store: e.target.value as "all" | "user" | "kb" })
                }
              >
                <option value="all">all</option>
                <option value="user">user</option>
                <option value="kb">kb</option>
              </select>
            </Field>
            <Field label="Memory Limit Tokens (64–8192)">
              <input
                className="sg-input"
                type="number"
                min={64}
                max={8192}
                value={policy.limit_tokens ?? 6144}
                onChange={(e) =>
                  onChange({ ...policy, limit_tokens: Number(e.target.value) || 6144 })
                }
              />
            </Field>
            <Field label="Native Budget Tokens">
              <input
                className="sg-input"
                type="number"
                min={256}
                max={131072}
                value={policy.native_budget_tokens ?? 16384}
                onChange={(e) =>
                  onChange({ ...policy, native_budget_tokens: Number(e.target.value) || 16384 })
                }
              />
            </Field>
            <Field label="Native CLI Tools & Warmup">
              <div className="sg-stack">
                <label className="sg-actions">
                  <input
                    type="checkbox"
                    checked={policy.native_tools ?? true}
                    onChange={(e) => onChange({ ...policy, native_tools: e.target.checked })}
                  />
                  <span>Enable Native CLI Tool Bank (--native-tools)</span>
                </label>
                <label className="sg-actions">
                  <input
                    type="checkbox"
                    checked={policy.warm_on_cold ?? true}
                    onChange={(e) => onChange({ ...policy, warm_on_cold: e.target.checked })}
                  />
                  <span>Warm bank on cold start</span>
                </label>
                <label className="sg-actions">
                  <input
                    type="checkbox"
                    checked={policy.ingest_conversations ?? true}
                    onChange={(e) => onChange({ ...policy, ingest_conversations: e.target.checked })}
                  />
                  <span>Ingest :8001 conversations into Embedded Aimee (--ingest-conversations)</span>
                </label>
              </div>
            </Field>
          </div>
        </Disclosure>
      )}
    </div>
  );
}
