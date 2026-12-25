import { useEffect, useState } from "react";
import type { OrderPreviewResponse, ReconfirmData } from "../types";
import {
  AlertTriangleIcon,
  ClockIcon,
  MapPinIcon,
  ReceiptIcon,
  ShieldAlertIcon,
} from "./Icons";

interface Props {
  preview: OrderPreviewResponse;
  reconfirm: ReconfirmData | null;
  busy: boolean;
  onConfirm: (highValueConfirmed: boolean) => void;
  onDismiss: () => void;
  onCancelReconfirm: () => void;
}

export default function OrderPreviewCard({
  preview,
  reconfirm,
  busy,
  onConfirm,
  onDismiss,
  onCancelReconfirm,
}: Props) {
  const [pendingLocalReconfirm, setPendingLocalReconfirm] = useState(false);

  useEffect(() => {
    setPendingLocalReconfirm(false);
  }, [preview.confirmation_id]);

  const needsReconfirm = Boolean(reconfirm) || pendingLocalReconfirm;
  const reconfirmTotal = reconfirm?.total_amount ?? preview.total_amount;
  const reconfirmThreshold = reconfirm?.threshold ?? preview.high_value_threshold_inr;

  function handleInitialConfirm() {
    if (preview.requires_high_value_confirm) {
      // Require an explicit second click locally without firing a failing place_order call.
      // Backend still independently enforces high_value_confirmed=true on every place_order request.
      setPendingLocalReconfirm(true);
      return;
    }
    onConfirm(false);
  }

  function handleDismiss() {
    setPendingLocalReconfirm(false);
    onDismiss();
  }

  function handleCancelReconfirm() {
    setPendingLocalReconfirm(false);
    onCancelReconfirm();
  }

  return (
    <div className="card preview-card" role="region" aria-label="Order Preview">
      <div className="panel-header">
        <h4 className="panel-title">
          <ReceiptIcon size={16} />
          <span>Order Preview</span>
        </h4>
        <span className="pill neutral">
          <ClockIcon size={12} />
          ETA {preview.eta_minutes} min
        </span>
      </div>

      <div className="preview-meta-card">
        <div className="panel-header">
          <div>
            <strong>{preview.restaurant.name}</strong>{" "}
            <code className="id-chip">{preview.restaurant.id}</code>
            <span className="muted"> · {preview.restaurant.cuisine}</span>
          </div>
          <span className={`pill ${preview.restaurant.is_open ? "open" : "closed"}`}>
            {preview.restaurant.is_open ? "Open" : "Closed"}
          </span>
        </div>

        <div className="preview-address-row">
          <MapPinIcon size={13} />
          <span>
            Deliver to: <strong>{preview.delivery_address}</strong>{" "}
            <span className="pill subtle">{preview.address_source}</span>
          </span>
        </div>

        {preview.restaurant.untrusted_description && (
          <div className="untrusted-box">
            <span className="untrusted-label">
              <ShieldAlertIcon size={12} />
              Untrusted restaurant note (inert data)
            </span>
            <p>{preview.restaurant.untrusted_description}</p>
          </div>
        )}
      </div>

      <ul className="preview-items">
        {preview.items.map((item) => (
          <li key={item.dish_id}>
            <span>
              <strong>{item.quantity}×</strong> {item.dish_name}{" "}
              <code className="id-chip">{item.dish_id}</code>
            </span>
            <strong>₹{item.line_total}</strong>
          </li>
        ))}
      </ul>

      <div className="preview-totals">
        <div><span className="muted">Subtotal</span><span>₹{preview.subtotal_amount}</span></div>
        <div><span className="muted">Delivery</span><span>₹{preview.delivery_fee}</span></div>
        <div><span className="muted">Tax</span><span>₹{preview.tax_amount}</span></div>
        <div className="total-line"><strong>Total</strong><strong>₹{preview.total_amount}</strong></div>
      </div>

      {preview.warnings.map((w, i) => (
        <div key={i} className="alert warn small">
          <AlertTriangleIcon size={15} />
          <span>{w}</span>
        </div>
      ))}

      {needsReconfirm ? (
        <div className="reconfirm-box" role="alertdialog" aria-label="High-value order confirmation">
          <div className="reconfirm-head">
            <ShieldAlertIcon size={17} />
            <span>High-Value Order — Second Confirmation Required</span>
          </div>
          <p>
            Your order total of <strong>₹{reconfirmTotal}</strong> exceeds the{" "}
            <strong>₹{reconfirmThreshold}</strong> threshold. Please explicitly confirm to place this order, or cancel to leave your cart unchanged.
          </p>
          <div className="row-actions">
            <button
              type="button"
              className="btn-danger"
              disabled={busy}
              onClick={() => onConfirm(true)}
            >
              {busy ? "Opening..." : `Proceed to Payment (₹${reconfirmTotal})`}
            </button>
            <button type="button" className="btn-ghost" disabled={busy} onClick={handleCancelReconfirm}>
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
            onClick={handleInitialConfirm}
          >
            {busy ? "Checking..." : "Proceed to Payment"}
          </button>
          <button type="button" className="btn-ghost" disabled={busy} onClick={handleDismiss}>
            Dismiss
          </button>
        </div>
      )}
    </div>
  );
}
