import { useEffect, useRef } from "react";
import type { RestaurantSwitchConflict } from "../types";
import { AlertTriangleIcon, CloseIcon, TrashIcon } from "./Icons";

interface Props {
  conflict: RestaurantSwitchConflict;
  busy: boolean;
  error: string | null;
  onKeepCart: () => void;
  onConfirmSwitch: () => void;
}

export default function SwitchRestaurantModal({
  conflict,
  busy,
  error,
  onKeepCart,
  onConfirmSwitch,
}: Props) {
  const keepBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    keepBtnRef.current?.focus();
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !busy) {
        onKeepCart();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [busy, onKeepCart]);

  const currentName = conflict.current_restaurant_name || "your current restaurant";
  const nextName = conflict.requested_restaurant_name || "the new restaurant";

  return (
    <div
      className="modal-overlay"
      role="dialog"
      aria-modal="true"
      aria-labelledby="switch-rest-title"
      onClick={() => {
        if (!busy) onKeepCart();
      }}
    >
      <div className="switch-rest-modal" onClick={(e) => e.stopPropagation()}>
        <div className="switch-rest-head">
          <span className="switch-rest-icon" aria-hidden="true">
            <AlertTriangleIcon size={20} />
          </span>
          <button
            type="button"
            className="menu-hero-close switch-rest-close"
            disabled={busy}
            aria-label="Keep current cart and close"
            onClick={onKeepCart}
          >
            <CloseIcon size={16} />
          </button>
        </div>

        <div className="switch-rest-body">
          <h2 id="switch-rest-title">Your cart already has items from {currentName}!</h2>
          <p>
            You can order from only one restaurant at a time. Would you like to switch to{" "}
            <strong>{nextName}</strong>?
          </p>
          {conflict.dish_name && (
            <div className="switch-rest-dish-note">
              Pending item: <strong>{conflict.quantity}× {conflict.dish_name}</strong>{" "}
              <code className="id-chip">{conflict.dish_id}</code>
            </div>
          )}
          {error && (
            <div className="alert error small" role="alert">
              <AlertTriangleIcon size={14} />
              <span>{error}</span>
            </div>
          )}
        </div>

        <div className="switch-rest-actions">
          <button
            ref={keepBtnRef}
            type="button"
            className="btn-ghost switch-keep-btn"
            disabled={busy}
            onClick={onKeepCart}
          >
            Keep Current Cart
          </button>
          <button
            type="button"
            className="switch-replace-btn"
            disabled={busy}
            onClick={onConfirmSwitch}
          >
            <TrashIcon size={14} />
            {busy ? "Switching..." : `Clear Cart & Add from ${nextName}`}
          </button>
        </div>
      </div>
    </div>
  );
}
