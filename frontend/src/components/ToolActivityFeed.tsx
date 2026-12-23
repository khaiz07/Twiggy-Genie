import { useState } from "react";
import type { ToolTraceItem } from "../types";

interface Props {
  items: ToolTraceItem[];
}

export default function ToolActivityFeed({ items }: Props) {
  const [open, setOpen] = useState(true);

  return (
    <section className="panel">
      <div className="panel-header">
        <h3>MCP Tool Activity ({items.length})</h3>
        <button type="button" className="btn-ghost small" onClick={() => setOpen((o) => !o)}>
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {open && (
        <div className="tool-feed">
          {items.length === 0 ? (
            <p className="muted small">Tool calls appear here live as Genie queries restaurants, menus, cart, and orders.</p>
          ) : (
            items.slice(-12).reverse().map((item) => (
              <div key={item.call_id} className={`tool-row ${item.running ? "running" : item.ok ? "ok" : "blocked"}`}>
                <div className="tool-row-top">
                  <code className="tool-name">{item.name}</code>
                  <span className="tool-badge">
                    {item.running ? "RUNNING" : item.ok ? "OK" : "BLOCKED"}
                  </span>
                  {typeof item.latency_ms === "number" && !item.running && (
                    <span className="muted small">{item.latency_ms}ms</span>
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
