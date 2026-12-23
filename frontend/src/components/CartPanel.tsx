import type { CartResponse } from "../types";

interface Props {
  cart: CartResponse | null;
  busy: boolean;
  onUpdateQty: (dishId: string, qty: number) => void;
  onRemoveItem: (dishId: string) => void;
  onClear: () => void;
  onPreview: () => void;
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
    <section className="panel">
      <div className="panel-header">
        <h3>Live Cart {hasItems ? `(${cart!.item_count})` : ""}</h3>
        {hasItems && (
          <button type="button" className="btn-ghost small" disabled={busy} onClick={onClear}>
            Clear
          </button>
        )}
      </div>

      {!hasItems ? (
        <p className="muted small">Your cart is empty. Ask Twiggy Genie to discover dishes and add them.</p>
      ) : (
        <div className="stack-sm">
          {cart!.restaurant && (
            <div className="cart-rest">
              <strong>{cart!.restaurant.name}</strong>
              <span className={`pill ${cart!.restaurant.is_open ? "open" : "closed"}`}>
                {cart!.restaurant.is_open ? "Open" : "Closed"}
              </span>
            </div>
          )}

          {cart!.has_stale_safety_issues && (
            <div className="alert error small">
              <strong>Action required:</strong> Some items conflict with your current profile or restaurant status. Reduce/remove affected items before checkout.
            </div>
          )}

          {cart!.warnings.map((w, idx) => (
            <div key={idx} className="alert warn small">{w}</div>
          ))}

          <ul className="cart-list">
            {cart!.items.map((item) => (
              <li key={item.dish_id} className="cart-item">
                <div>
                  <div className="cart-item-title">
                    {item.name} <span className="muted small">({item.dish_id})</span>
                  </div>
                  <div className="muted small">
                    ₹{item.unit_price} · {item.prep_minutes}m prep · {item.veg_type}
                    {item.jain_friendly ? " · jain" : ""}
                  </div>
                </div>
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
                  <span>{item.quantity}</span>
                  <button
                    type="button"
                    className="btn-qty"
                    disabled={busy || item.quantity >= 50}
                    aria-label={`Increase quantity for ${item.name}`}
                    onClick={() => onUpdateQty(item.dish_id, item.quantity + 1)}
                  >
                    +
                  </button>
                  <button
                    type="button"
                    className="btn-ghost small"
                    disabled={busy}
                    onClick={() => onRemoveItem(item.dish_id)}
                  >
                    Remove
                  </button>
                </div>
              </li>
            ))}
          </ul>

          <div className="cart-totals">
            <div><span>Total</span><strong>₹{cart!.total_amount}</strong></div>
            {cart!.estimated_eta_minutes !== null && (
              <div className="muted small">
                <span>Estimated ETA</span>
                <span>{cart!.estimated_eta_minutes} min</span>
              </div>
            )}
          </div>

          <button
            type="button"
            className="btn-primary"
            disabled={busy || cart!.has_stale_safety_issues}
            onClick={onPreview}
          >
            Preview Order
          </button>
        </div>
      )}
    </section>
  );
}
