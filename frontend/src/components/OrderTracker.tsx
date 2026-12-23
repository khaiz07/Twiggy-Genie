import type { OrderTrackingData } from "../types";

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

  return (
    <section className="panel">
      <div className="panel-header">
        <h3>Order {order.order_number}</h3>
        <span className={`pill ${isCancelled ? "closed" : "open"}`}>{order.status}</span>
      </div>
      <div className="small stack-xs">
        <div><strong>{order.restaurant_name}</strong> · ₹{order.total_amount}</div>
        <div className="muted">Deliver to: {order.delivery_address}</div>
        {!isCancelled && typeof order.estimated_minutes_remaining === "number" && (
          <div className="muted">Remaining ETA: {order.estimated_minutes_remaining} min</div>
        )}
      </div>

      {!isCancelled && (
        <ol className="stepper">
          {STEPS.map((step, idx) => (
            <li key={step} className={idx <= currentIdx ? "done" : ""}>
              {step.replace(/_/g, " ")}
            </li>
          ))}
        </ol>
      )}

      {order.cancel_reason && (
        <p className="muted small">Cancel reason: {order.cancel_reason}</p>
      )}

      <div className="row-actions">
        <button
          type="button"
          className="btn-ghost small"
          disabled={busy}
          onClick={() => onRefresh(order.order_id)}
        >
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
