import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { getDishMedia } from "../data/foodMedia";
import type { SmartSuggestionsResponse, UserProfile } from "../types";
import { DishMediaThumb } from "./CatalogArtwork";
import {
  AlertTriangleIcon,
  ClockIcon,
  RefreshIcon,
  SparkleIcon,
  StarIcon,
} from "./Icons";

interface Props {
  profile: UserProfile;
  onAskGenie: (prompt: string) => void;
}

function vegMarkClass(vegType: string): string {
  if (vegType === "egg") return "veg-mark egg";
  if (vegType === "nonveg") return "veg-mark nonveg";
  return "veg-mark";
}

export default function SmartSuggestions({ profile, onAskGenie }: Props) {
  const [data, setData] = useState<SmartSuggestionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadSuggestions = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const localHour = new Date().getHours();
      const res = await api.getSmartSuggestions({ hour: localHour, limit: 6 });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load smart suggestions.");
    } finally {
      setLoading(false);
    }
  }, [profile.city, profile.diet, profile.profile_version]);

  useEffect(() => {
    void loadSuggestions();
  }, [loadSuggestions]);

  return (
    <section className="smart-suggestions-section" aria-label="Smart Suggestions">
      <div className="smart-suggestions-head">
        <div>
          <div className="smart-kicker">
            <SparkleIcon size={12} />
            <span>Smart Suggestions</span>
            {data?.weather.available && data.weather.label && (
              <span className="smart-weather-pill">{data.weather.label}</span>
            )}
          </div>
          <h2 className="discover-title">
            {data ? data.heading : "Picking dishes for this moment..."}
          </h2>
          {data && <p className="small muted">{data.explanation}</p>}
        </div>

        <button
          type="button"
          className="btn-ghost small"
          disabled={loading}
          onClick={() => void loadSuggestions()}
          aria-label="Refresh smart suggestions"
        >
          <RefreshIcon size={13} />
          Refresh
        </button>
      </div>

      {error && (
        <div className="discover-error" role="alert">
          <AlertTriangleIcon size={16} />
          <span className="grow small">{error}</span>
          <button type="button" className="btn-ghost small" onClick={() => void loadSuggestions()}>
            Retry
          </button>
        </div>
      )}

      {loading ? (
        <div className="smart-grid" aria-busy="true" aria-label="Loading smart suggestions">
          {[0, 1, 2].map((idx) => (
            <div key={idx} className="smart-card smart-skeleton">
              <span className="skeleton skeleton-dish-thumb" />
              <div className="skeleton-dish-body">
                <span className="skeleton skeleton-title" />
                <span className="skeleton skeleton-line short" />
                <span className="skeleton skeleton-pill" />
              </div>
            </div>
          ))}
        </div>
      ) : data && data.items.length === 0 ? (
        <div className="smart-empty">
          <p className="small muted">
            {data.empty_reason || "No safe suggestions match your profile right now."}
          </p>
        </div>
      ) : data ? (
        <div className="smart-grid">
          {data.items.map((item, idx) => {
            const dishMedia = getDishMedia(item.dish_name);
            return (
              <article
                key={item.dish_id}
                className="smart-card"
                style={{ animationDelay: `${Math.min(idx, 5) * 35}ms` }}
              >
                <div className="smart-card-top">
                  <DishMediaThumb
                    name={item.dish_name}
                    vegType={item.veg_type}
                    jainFriendly={item.jain_friendly}
                    imageUrl={dishMedia?.src}
                    alt={dishMedia?.alt}
                    isRepresentative={dishMedia?.isRepresentative}
                  />
                  <div className="smart-card-body">
                    <div className="smart-card-title-row">
                      <span
                        className={vegMarkClass(item.veg_type)}
                        title={item.veg_type}
                        aria-label={item.veg_type}
                      />
                      <h3>{item.dish_name}</h3>
                    </div>
                    <p className="smart-card-rest">
                      {item.restaurant_name} · {item.cuisine}
                    </p>
                    <div className="smart-card-badges">
                      {item.jain_friendly && <span className="pill diet-jain">Jain</span>}
                      {item.match_reasons.slice(0, 1).map((r) => (
                        <span key={r} className="smart-reason-pill">
                          {r}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>

                <div className="smart-card-meta">
                  <strong className="smart-card-price">₹{item.price}</strong>
                  <span className="rest-metric-dot" aria-hidden="true" />
                  <span className="smart-meta-item">
                    <StarIcon size={11} />
                    {Number(item.rating).toFixed(1)}
                  </span>
                  {item.estimated_eta_minutes !== null && (
                    <>
                      <span className="rest-metric-dot" aria-hidden="true" />
                      <span className="smart-meta-item">
                        <ClockIcon size={11} />
                        ~{item.estimated_eta_minutes}m
                      </span>
                    </>
                  )}
                </div>

                <button
                  type="button"
                  className="menu-add-genie-btn smart-add-btn"
                  onClick={() =>
                    onAskGenie(
                      `Add 1 portion of ${item.dish_name} (${item.dish_id}) from ${item.restaurant_name} (${item.restaurant_id}) to my cart.`
                    )
                  }
                >
                  <SparkleIcon size={13} />
                  Add via Genie
                </button>
              </article>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}
