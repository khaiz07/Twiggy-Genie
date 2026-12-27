import { useState } from "react";
import type { ToolTraceItem } from "../types";
import { ActivityIcon, ChevronIcon } from "./Icons";

interface Props {
  items: ToolTraceItem[];
}

export interface ToolArgChip {
  key: string;
  label: string;
}

const SAFE_ID_RE = /^[A-Za-z0-9_-]{1,36}$/;
const SAFE_LABEL_RE = /^[A-Za-z0-9 &/'.,()-]{1,40}$/;

function isSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && Number.isFinite(value);
}

function isSafeFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

const ALLOWED_ARG_FORMATTERS: Record<string, (value: unknown) => string | null> = {
  city: (v) =>
    typeof v === "string" && SAFE_LABEL_RE.test(v.trim()) ? `city: ${v.trim()}` : null,
  cuisine: (v) =>
    typeof v === "string" && SAFE_LABEL_RE.test(v.trim()) ? `cuisine: ${v.trim()}` : null,
  veg_only: (v) => (typeof v === "boolean" ? `veg_only: ${String(v)}` : null),
  max_price: (v) => (isSafeInt(v) && v >= 0 ? `max_price: ₹${v}` : null),
  min_rating: (v) =>
    isSafeFiniteNumber(v) && v >= 0 && v <= 5 ? `min_rating: ${Number(v.toFixed(1))}` : null,
  max_eta: (v) => (isSafeInt(v) && v >= 0 ? `max_eta: ${v} min` : null),
  restaurant_id: (v) =>
    typeof v === "string" && SAFE_ID_RE.test(v.trim()) ? `restaurant_id: ${v.trim()}` : null,
  dish_id: (v) =>
    typeof v === "string" && SAFE_ID_RE.test(v.trim()) ? `dish_id: ${v.trim()}` : null,
  replace_dish_id: (v) =>
    typeof v === "string" && SAFE_ID_RE.test(v.trim()) ? `replace_dish_id: ${v.trim()}` : null,
  order_id: (v) =>
    typeof v === "string" && SAFE_ID_RE.test(v.trim()) ? `order_id: ${v.trim()}` : null,
  quantity: (v) => (isSafeInt(v) && v >= 0 ? `quantity: ${v}` : null),
  replace_cart: (v) => (typeof v === "boolean" ? `replace_cart: ${String(v)}` : null),
  high_value_confirmed: (v) =>
    typeof v === "boolean" ? `high_value_confirmed: ${String(v)}` : null,
};

const DISPLAY_ORDER = [
  "city",
  "cuisine",
  "veg_only",
  "max_price",
  "min_rating",
  "max_eta",
  "restaurant_id",
  "dish_id",
  "replace_dish_id",
  "quantity",
  "replace_cart",
  "order_id",
  "high_value_confirmed",
] as const;

/**
 * Extract strictly allow-listed, sanitized display chips from tool arguments.
 *
 * Explicitly excludes tokens, passwords, confirmation IDs, delivery addresses,
 * coordinates, `reason`, and any unknown or arbitrary free-text values.
 */
export function formatToolArgChips(args: Record<string, unknown> | undefined | null): ToolArgChip[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) {
    return [];
  }
  const chips: ToolArgChip[] = [];
  for (const key of DISPLAY_ORDER) {
    if (!Object.prototype.hasOwnProperty.call(args, key)) {
      continue;
    }
    const rawValue = args[key];
    if (rawValue === undefined || rawValue === null) {
      continue;
    }
    const formatter = ALLOWED_ARG_FORMATTERS[key];
    if (!formatter) {
      continue;
    }
    const label = formatter(rawValue);
    if (label) {
      chips.push({ key, label });
    }
  }
  return chips;
}

export default function ToolActivityFeed({ items }: Props) {
  const [open, setOpen] = useState(true);

  return (
    <section className="panel activity-panel">
      <div className="panel-header">
        <h3 className="panel-title">
          <span className="panel-title-icon subtle" aria-hidden="true">
            <ActivityIcon size={14} />
          </span>
          <span>MCP Tool Activity</span>
          <span className="pill subtle">{items.length}</span>
        </h3>
        <button
          type="button"
          className="btn-ghost small"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          <span
            style={{
              display: "inline-flex",
              transform: open ? "rotate(0deg)" : "rotate(-90deg)",
              transition: "transform 0.16s ease",
            }}
          >
            <ChevronIcon size={13} />
          </span>
          {open ? "Hide" : "Show"}
        </button>
      </div>

      {open && (
        <div className="tool-feed">
          {items.length === 0 ? (
            <div className="activity-empty">
              <ActivityIcon size={16} />
              <span>Tool calls appear live as Genie queries restaurants, menus, cart, and orders.</span>
            </div>
          ) : (
            items.slice(-12).reverse().map((item) => {
              const chips = formatToolArgChips(item.args);
              return (
                <div
                  key={item.call_id}
                  className={`tool-row ${item.running ? "running" : item.ok ? "ok" : "blocked"}`}
                >
                  <div className="tool-row-top">
                    <code className="tool-name">{item.name}</code>
                    <span className="tool-badge">
                      {item.running ? "RUNNING" : item.ok ? "OK" : "BLOCKED"}
                    </span>
                    {typeof item.latency_ms === "number" && !item.running && (
                      <span className="tool-latency">{item.latency_ms}ms</span>
                    )}
                  </div>
                  {chips.length > 0 && (
                    <div className="tool-args" aria-label="Sanitized tool arguments">
                      {chips.map((chip) => (
                        <span key={chip.key} className="tool-arg-chip">
                          {chip.label}
                        </span>
                      ))}
                    </div>
                  )}
                  {item.summary && <p className="tool-summary">{item.summary}</p>}
                </div>
              );
            })
          )}
        </div>
      )}
    </section>
  );
}
