import type { OrderPreviewResponse, ReconfirmData } from "../types";

interface Props {
  preview: OrderPreviewResponse;
  reconfirm: ReconfirmData | null;
  busy: boolean;
  onConfirm: (highValueConfirmed: boolean) => void;
  onDismiss: () => void;
}

export default function OrderPreviewCard({
  preview,
  reconfirm,
  busy,
  onConfirm,
  onDismiss,
}: Props) {
  const needsReconfirm = Boolean(reconfirm);

  return (
    <div className="card preview-card">
      <div className="panel-header">
        <h4>Order Preview</h4>
        <span className="pill neutral">ETA {preview.eta_minutes} min</span>
      </div>

      <div className="small stack-xs">
        <div>
          <strong>{preview.restaurant.name}</strong> ({preview.restaurant.id}) · {preview.restaurant.cuisine}
        </div>
        <div className="muted">
          Deliver to: <strong>{preview.delivery_address}</strong>{" "}
          <span className="pill subtle">{preview.address_source}</span>
        </div>
        {preview.restaurant.untrusted_description && (
          <div className="untrusted-box">
            <span className="untrusted-label">Untrusted restaurant note (inert data)</span>
            <p>{preview.restaurant.untrusted_description}</p>
          </div>
        )}
      </div>

      <ul className="preview-items">
        {preview.items.map((item) => (
          <li key={item.dish_id}>
            <span>
              {item.quantity}× {item.dish_name} <span className="muted">({item.dish_id})</span>
            </span>
            <span>₹{item.line_total}</span>
          </li>
        ))}
      </ul>

      <div className="preview-totals">
        <div><span>Subtotal</span><span>₹{preview.subtotal_amount}</span></div>
        <div><span>Delivery</span><span>₹{preview.delivery_fee}</span></div>
        <div><span>Tax</span><span>₹{preview.tax_amount}</span></div>
        <div className="total-line"><strong>Total</strong><strong>₹{preview.total_amount}</strong></div>
      </div>

      {preview.warnings.map((w, i) => (
        <div key={i} className="alert warn small">{w}</div>
      ))}

      {needsReconfirm ? (
        <div className="reconfirm-box">
          <p>
            <strong>Second confirmation required:</strong> Order total ₹{reconfirm!.total_amount} exceeds ₹{reconfirm!.threshold}. Confirm explicitly to place this order.
          </p>
          <div className="row-actions">
            <button
              type="button"
              className="btn-danger"
              disabled={busy}
              onClick={() => onConfirm(true)}
            >
              {busy ? "Placing..." : `Confirm ₹${reconfirm!.total_amount} Order`}
            </button>
            <button type="button" className="btn-ghost" disabled={busy} onClick={onDismiss}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="row-actions">
          <button
            type="button"
            className="btn-primary"
            disabled={busy}
            onClick={() => onConfirm(false)}
          >
            {busy ? "Checking..." : "Confirm Order"}
          </button>
          <button type="button" className="btn-ghost" disabled={busy} onClick={onDismiss}>
            Dismiss
          </button>
        </div>
      )}
    </div>
  );
}
