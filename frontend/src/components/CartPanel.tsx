import type { CartResponse } from "../types";
import {
  AlertTriangleIcon,
  CartIcon,
  ClockIcon,
  ReceiptIcon,
  TrashIcon,
} from "./Icons";

interface Props {
  cart: CartResponse | null;
  busy: boolean;
  onUpdateQty: (dishId: string, qty: number) => void;
  onRemoveItem: (dishId: string) => void;
  onClear: () => void;
  onPreview: () => void;
}

function vegMarkClass(vegType: string): string {
  if (vegType === "egg") return "veg-mark egg";
  if (vegType === "nonveg") return "veg-mark nonveg";
  return "veg-mark";
}

export default function CartPanel({
  cart,
  busy,
  onUpdateQty,
  onRemoveItem,
  onClear,
  onPreview,
}: Props) {
  const hasItems = Boolean(cart && cart.items.length > 0);

  return (
    <section className="panel cart-panel">
      <div className="panel-header">
        <h3 className="panel-title">
          <span className="panel-title-icon" aria-hidden="true">
            <CartIcon size={15} />
          </span>
          <span>Live Cart</span>
          {hasItems && <span className="count-badge">{cart!.item_count}</span>}
        </h3>
        {hasItems && (
          <button type="button" className="btn-ghost small" disabled={busy} onClick={onClear}>
            <TrashIcon size={12} />
            Clear
          </button>
        )}
      </div>

      {!hasItems ? (
        <div className="panel-empty cart-empty">
          <span className="empty-icon-circle" aria-hidden="true">
            <CartIcon size={22} />
          </span>
          <strong>Your cart is empty</strong>
          <span>Ask Twiggy Genie to discover restaurants and add dishes to get started.</span>
        </div>
      ) : (
        <div className="stack-sm">
          {cart!.restaurant && (
            <div className="cart-rest">
              <div className="cart-rest-info">
                <span className="cart-rest-kicker">Ordering from</span>
                <span className="cart-rest-name">{cart!.restaurant.name}</span>
                <span className="cart-rest-meta">{cart!.restaurant.cuisine} · {cart!.restaurant.city}</span>
              </div>
              <span className={`pill ${cart!.restaurant.is_open ? "open" : "closed"}`}>
                {cart!.restaurant.is_open ? "Open" : "Closed"}
              </span>
            </div>
          )}

          {cart!.has_stale_safety_issues && (
            <div className="alert error small" role="alert">
              <AlertTriangleIcon size={15} />
              <span>
                <strong>Action required:</strong> Some items conflict with your current profile or restaurant status. Reduce or remove affected items before checkout.
              </span>
            </div>
          )}

          {cart!.warnings.map((w, idx) => (
            <div key={idx} className="alert warn small">
              <AlertTriangleIcon size={15} />
              <span>{w}</span>
            </div>
          ))}

          <ul className="cart-list">
            {cart!.items.map((item) => (
              <li key={item.dish_id} className="cart-item">
                <div className="grow">
                  <div className="cart-item-title">
                    <span
                      className={vegMarkClass(item.veg_type)}
                      title={item.veg_type}
                      aria-label={item.veg_type}
                    />
                    <span>{item.name}</span>
                    <code className="id-chip">{item.dish_id}</code>
                  </div>
                  <div className="cart-item-meta">
                    <span>₹{item.unit_price} each</span>
                    <span>·</span>
                    <span>{item.prep_minutes}m prep</span>
                    {item.jain_friendly && <span className="pill diet-jain">Jain</span>}
                    {item.allergens.length > 0 && (
                      <span className="pill warn">
                        {item.allergens.map((a) => a.replace(/_/g, " ")).join(", ")}
                      </span>
                    )}
                  </div>
                </div>

                <div className="cart-item-actions">
                  <strong className="small">₹{item.line_total}</strong>
                  <div className="qty-controls">
                    <button
                      type="button"
                      className="btn-qty"
                      disabled={busy}
                      aria-label={`Decrease quantity for ${item.name}`}
                      onClick={() => onUpdateQty(item.dish_id, item.quantity - 1)}
                    >
                      −
                    </button>
                    <span className="qty-val">{item.quantity}</span>
                    <button
                      type="button"
                      className="btn-qty"
                      disabled={busy || item.quantity >= 50}
                      aria-label={`Increase quantity for ${item.name}`}
                      onClick={() => onUpdateQty(item.dish_id, item.quantity + 1)}
                    >
                      +
                    </button>
                  </div>
                  <button
                    type="button"
                    className="remove-link"
                    disabled={busy}
                    onClick={() => onRemoveItem(item.dish_id)}
                  >
                    <TrashIcon size={11} />
                    Remove
                  </button>
                </div>
              </li>
            ))}
          </ul>

          <div className="cart-totals cart-receipt">
            <div className="receipt-heading">Bill Summary</div>
            <div>
              <span className="muted">Subtotal</span>
              <span>₹{cart!.subtotal_amount}</span>
            </div>
            <div>
              <span className="muted">Delivery fee</span>
              <span>₹{cart!.delivery_fee}</span>
            </div>
            <div>
              <span className="muted">Taxes</span>
              <span>₹{cart!.tax_amount}</span>
            </div>
            {cart!.estimated_eta_minutes !== null && (
              <div>
                <span className="muted" style={{ display: "inline-flex", alignItems: "center", gap: "0.3rem" }}>
                  <ClockIcon size={12} />
                  Estimated ETA
                </span>
                <span className="pill neutral">{cart!.estimated_eta_minutes} min</span>
              </div>
            )}
            <div className="total-line">
              <strong>Total</strong>
              <strong className="total-amount">₹{cart!.total_amount}</strong>
            </div>
          </div>

          <button
            type="button"
            className="btn-primary full cart-preview-cta"
            disabled={busy || cart!.has_stale_safety_issues}
            onClick={onPreview}
          >
            <ReceiptIcon size={15} />
            Preview Order
          </button>
        </div>
      )}
    </section>
  );
}
