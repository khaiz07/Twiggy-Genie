import type { PreferenceMemoryData } from "../types";
import { AlertTriangleIcon, ClockIcon, HistoryIcon, PlusIcon, ShieldCheckIcon } from "./Icons";

interface Props {
  memory: PreferenceMemoryData;
  busy?: boolean;
  onApproveAdd: (prompt: string) => void;
}

function vegMarkClass(vegType: string | null): string {
  if (vegType === "egg") return "veg-mark egg";
  if (vegType === "nonveg") return "veg-mark nonveg";
  return "veg-mark";
}

function timesLabel(count: number): string {
  if (count === 1) return "Ordered once";
  if (count === 2) return "Ordered twice";
  return `Ordered ${count} times`;
}

export default function UsualOrderCard({ memory, busy = false, onApproveAdd }: Props) {
  if (!memory.has_history || memory.recommended_dishes.length === 0) {
    return null;
  }

  return (
    <div className="usual-card" role="region" aria-label="Your past order recommendations">
      <div className="usual-card-head">
        <span className="usual-card-kicker">
          <HistoryIcon size={13} />
          <span>From Your Past Orders</span>
        </span>
        <span className="xs muted">
          {memory.total_qualifying_orders} past {memory.total_qualifying_orders === 1 ? "order" : "orders"}
        </span>
      </div>

      {memory.is_ambiguous && memory.ambiguity_reason && (
        <div className="usual-note">
          <AlertTriangleIcon size={13} />
          <span>{memory.ambiguity_reason}</span>
        </div>
      )}

      <div className="usual-dish-list">
        {memory.recommended_dishes.slice(0, 3).map((dish) => {
          const canAdd = dish.eligible_to_add;
          const addPrompt = `Add ${dish.last_quantity} portion${dish.last_quantity === 1 ? "" : "s"} of ${dish.dish_name} (${dish.dish_id}) from ${dish.restaurant_name} (${dish.restaurant_id}) to my cart.`;

          return (
            <div key={`${dish.restaurant_id}-${dish.dish_id}`} className={`usual-dish-row ${canAdd ? "" : "is-blocked"}`}>
              <div className="usual-dish-info">
                <div className="usual-dish-title">
                  {dish.veg_type && (
                    <span
                      className={vegMarkClass(dish.veg_type)}
                      title={dish.veg_type}
                      aria-label={dish.veg_type}
                    />
                  )}
                  <strong>{dish.dish_name}</strong>
                  <code className="id-chip">{dish.dish_id}</code>
                </div>

                <div className="usual-dish-meta">
                  <span>{dish.restaurant_name}</span>
                  <span>·</span>
                  <span>{timesLabel(dish.order_count)}</span>
                  {dish.estimated_eta_minutes !== null && canAdd && (
                    <>
                      <span>·</span>
                      <span className="inline-flex">
                        <ClockIcon size={11} /> ~{dish.estimated_eta_minutes}m
                      </span>
                    </>
                  )}
                </div>

                <div className="usual-dish-badges">
                  {dish.jain_friendly && <span className="pill diet-jain">Jain-friendly</span>}
                  {dish.allergens.length > 0 && (
                    <span className={`pill ${dish.allergens_ok ? "warn" : "closed"}`}>
                      {dish.allergens_ok ? "Contains: " : "Blocked allergen: "}
                      {dish.allergens.map((a) => a.replace(/_/g, " ")).join(", ")}
                    </span>
                  )}
                  {dish.price_changed && dish.current_price !== null && (
                    <span className="pill warn">
                      Was ₹{dish.historical_unit_price}, now ₹{dish.current_price}
                    </span>
                  )}
                  {dish.over_budget && (
                    <span className="pill warn">Above default budget</span>
                  )}
                </div>

                {!canAdd && (
                  <div className="usual-blocked-reason">
                    <AlertTriangleIcon size={12} />
                    <span>{dish.reason_summary}</span>
                  </div>
                )}
              </div>

              <div className="usual-dish-action">
                <strong className="usual-dish-price">
                  {dish.current_price !== null ? `₹${dish.current_price}` : "N/A"}
                </strong>
                {canAdd ? (
                  <button
                    type="button"
                    className="btn-primary small usual-add-btn"
                    disabled={busy}
                    onClick={() => onApproveAdd(addPrompt)}
                  >
                    <PlusIcon size={13} />
                    Add to Cart
                  </button>
                ) : (
                  <span className="pill closed">Unavailable</span>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {memory.safe_alternatives.length > 0 && (
        <div className="usual-alts">
          <div className="usual-alts-head">
            <ShieldCheckIcon size={12} />
            <span>Safe alternatives currently available</span>
          </div>
          <div className="usual-alts-list">
            {memory.safe_alternatives.map((alt) => {
              const rname = memory.target_restaurant_name || memory.recommended_dishes[0]?.restaurant_name || "";
              const rid = memory.target_restaurant_id || memory.recommended_dishes[0]?.restaurant_id || "";
              return (
                <button
                  key={alt.dish_id}
                  type="button"
                  className="suggested-reply-chip"
                  disabled={busy}
                  onClick={() =>
                    onApproveAdd(`Add 1 portion of ${alt.name} (${alt.dish_id}) from ${rname} (${rid}) to my cart.`)
                  }
                >
                  <span>
                    {alt.name} ({alt.dish_id}) · ₹{alt.price}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
