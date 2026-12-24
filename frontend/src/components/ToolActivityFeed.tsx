import { useState } from "react";
import type { ToolTraceItem } from "../types";
import { ActivityIcon, ChevronIcon } from "./Icons";

interface Props {
  items: ToolTraceItem[];
}

export default function ToolActivityFeed({ items }: Props) {
  const [open, setOpen] = useState(true);

  return (
    <section className="panel">
      <div className="panel-header">
        <h3 className="panel-title">
          <ActivityIcon size={15} />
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
            <div className="panel-empty">
              <ActivityIcon size={20} />
              <span>Tool calls appear here live as Genie queries restaurants, menus, cart, and orders.</span>
            </div>
          ) : (
            items.slice(-12).reverse().map((item) => (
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
                {item.summary && <p className="tool-summary">{item.summary}</p>}
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}
