import type { OrderTrackingData } from "../types";
import { ClockIcon, MapPinIcon, RefreshIcon, UtensilsIcon } from "./Icons";

const STEPS = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"] as const;

interface Props {
  order: OrderTrackingData;
  busy: boolean;
  onRefresh: (orderId: string) => void;
  onCancel: (orderId: string) => void;
}

export default function OrderTracker({ order, busy, onRefresh, onCancel }: Props) {
  const isCancelled = order.status === "CANCELLED";
  const currentIdx = STEPS.indexOf(order.status as (typeof STEPS)[number]);
  const canCancel = order.status === "PLACED" || order.status === "ACCEPTED";
  const progressPct =
    currentIdx >= 0 ? Math.round(((currentIdx + 1) / STEPS.length) * 100) : 0;

  return (
    <section className="panel order-tracker-panel">
      <div className="panel-header">
        <h3 className="panel-title">
          <UtensilsIcon size={15} />
          <span className="mono" style={{ fontSize: "0.84rem" }}>{order.order_number}</span>
        </h3>
        <span className={`pill status-pill ${isCancelled ? "closed" : "open"}`}>
          {order.status.replace(/_/g, " ")}
        </span>
      </div>

      <div className="preview-meta-card">
        <div>
          <strong>{order.restaurant_name}</strong> · <strong>₹{order.total_amount}</strong>
        </div>
        <div className="preview-address-row xs muted">
          <MapPinIcon size={12} />
          <span>{order.delivery_address}</span>
        </div>
        {!isCancelled && typeof order.estimated_minutes_remaining === "number" && (
          <div style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem" }} className="xs">
            <ClockIcon size={12} />
            <span className="pill neutral">Remaining ETA: {order.estimated_minutes_remaining} min</span>
          </div>
        )}
      </div>

      {!isCancelled && (
        <>
          <div className="tracker-progress" aria-label={`Delivery progress ${progressPct}%`}>
            <div className="tracker-progress-track">
              <div
                className={`tracker-progress-fill ${order.status === "DELIVERED" ? "is-complete" : ""}`}
                style={{ width: `${progressPct}%` }}
              />
            </div>
            <span className="xs muted tracker-progress-label">{progressPct}%</span>
          </div>

          <ol className="stepper">
            {STEPS.map((step, idx) => {
              const done = idx <= currentIdx;
              const current = idx === currentIdx;
              return (
                <li
                  key={step}
                  className={`${done ? "done" : ""} ${current ? "current" : ""}`.trim()}
                >
                  <span className="step-dot" aria-hidden="true">
                    {done ? "✓" : ""}
                  </span>
                  <span>{step.replace(/_/g, " ")}</span>
                </li>
              );
            })}
          </ol>
        </>
      )}

      {order.cancel_reason && (
        <p className="alert error small">Cancel reason: {order.cancel_reason}</p>
      )}

      <div className="row-actions">
        <button
          type="button"
          className="btn-ghost small"
          disabled={busy}
          onClick={() => onRefresh(order.order_id)}
        >
          <RefreshIcon size={13} className={busy ? "spin" : undefined} />
          Refresh Status
        </button>
        {canCancel && (
          <button
            type="button"
            className="btn-danger-outline small"
            disabled={busy}
            onClick={() => onCancel(order.order_id)}
          >
            Cancel Order
          </button>
        )}
      </div>
    </section>
  );
}
