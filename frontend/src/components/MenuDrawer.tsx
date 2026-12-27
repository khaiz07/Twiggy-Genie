import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type { DishSummary, RestaurantMenuResponse, UserProfile } from "../types";
import { getCuisineImage, getDishMedia } from "../data/foodMedia";
import { CuisineEmblemIcon, DishMediaThumb, RestaurantCoverArtwork } from "./CatalogArtwork";
import {
  AlertTriangleIcon,
  ClockIcon,
  CloseIcon,
  FlameIcon,
  MapPinIcon,
  SearchIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  SparkleIcon,
  StarIcon,
  UtensilsIcon,
} from "./Icons";

interface Props {
  restaurantId: string;
  profile: UserProfile;
  onAskGenie: (prompt: string) => void;
  onClose: () => void;
}

type DishDietFilter = "all" | "veg" | "jain" | "egg" | "nonveg";
type DishSortOption = "price_asc" | "price_desc" | "rating_desc" | "prep_asc";

// Mirrors backend/app/services/guardrail_service.py DIET_ALLOWED_VEG_TYPES
const DIET_ALLOWED_VEG_TYPES: Record<string, Set<string>> = {
  veg: new Set(["veg"]),
  jain: new Set(["veg"]), // Also requires dish.jain_friendly === true
  eggetarian: new Set(["veg", "egg"]),
  nonveg: new Set(["veg", "egg", "nonveg"]),
};

const FILTER_OPTIONS: Array<{ key: DishDietFilter; label: string }> = [
  { key: "all", label: "All" },
  { key: "veg", label: "Vegetarian" },
  { key: "jain", label: "Jain-friendly" },
  { key: "egg", label: "Egg" },
  { key: "nonveg", label: "Non-veg" },
];

function vegMarkClass(vegType: string): string {
  if (vegType === "egg") return "veg-mark egg";
  if (vegType === "nonveg") return "veg-mark nonveg";
  return "veg-mark";
}

function priceBandLabel(band: number): string {
  const clamped = Math.min(4, Math.max(1, Math.round(band || 1)));
  return "₹".repeat(clamped);
}

function normalizeAllergenKey(value: string): string {
  return value.trim().toLowerCase().replace(/[\s-]+/g, "_");
}

function evaluateClientProfileConflicts(
  dish: DishSummary,
  profile: UserProfile
): {
  dietConflict: string | null;
  allergenConflicts: string[];
} {
  const allowed = DIET_ALLOWED_VEG_TYPES[profile.diet] ?? new Set();
  const vegType = (dish.veg_type || "").toLowerCase();
  let dietConflict: string | null = null;
  if (!allowed.has(vegType)) {
    dietConflict = `Blocked by your ${profile.diet} diet`;
  } else if (profile.diet === "jain" && !dish.jain_friendly) {
    dietConflict = "Not Jain-friendly (blocked by your jain diet)";
  }

  const userAllergens = new Set((profile.allergens || []).map(normalizeAllergenKey));
  const allergenConflicts = (dish.allergens || []).filter((alg) =>
    userAllergens.has(normalizeAllergenKey(alg))
  );
  // Mirrors backend fail-safe: egg-type dish is also blocked when user blocks egg allergen.
  if (vegType === "egg" && userAllergens.has("egg") && !allergenConflicts.some((a) => normalizeAllergenKey(a) === "egg")) {
    allergenConflicts.push("egg");
  }

  return { dietConflict, allergenConflicts };
}

function renderSpiceBadge(level: number) {
  if (!level || level <= 0) return null;
  const clamped = Math.min(5, Math.max(0, Math.round(level)));
  const label = clamped >= 4 ? "Spicy" : clamped >= 2 ? "Medium" : "Mild";
  return (
    <span className="menu-spice-pill" title={`Spice level ${clamped} of 5`}>
      <FlameIcon size={11} />
      <span>
        {label} ({clamped}/5)
      </span>
    </span>
  );
}

export default function MenuDrawer({ restaurantId, profile, onAskGenie, onClose }: Props) {
  const [data, setData] = useState<RestaurantMenuResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [dietFilter, setDietFilter] = useState<DishDietFilter>("all");
  const [sortBy, setSortBy] = useState<DishSortOption>("price_asc");

  const requestClose = useCallback(() => {
    if (closing) return;
    setClosing(true);
    window.setTimeout(() => {
      onClose();
    }, 220);
  }, [closing, onClose]);

  const loadMenu = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getRestaurantMenu(restaurantId);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load restaurant menu.");
    } finally {
      setLoading(false);
    }
  }, [restaurantId]);

  useEffect(() => {
    void loadMenu();
  }, [loadMenu]);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        requestClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [requestClose]);

  const minDishEta = useMemo<number | null>(() => {
    if (!data || data.dishes.length === 0) return null;
    const etas = data.dishes
      .map((d) => d.estimated_eta_minutes)
      .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
    return etas.length > 0 ? Math.min(...etas) : null;
  }, [data]);

  const filteredDishes = useMemo<DishSummary[]>(() => {
    if (!data) return [];
    const q = searchQuery.trim().toLowerCase();

    const filtered = data.dishes.filter((dish) => {
      if (dietFilter === "veg" && dish.veg_type !== "veg") return false;
      if (dietFilter === "jain" && !dish.jain_friendly) return false;
      if (dietFilter === "egg" && dish.veg_type !== "egg") return false;
      if (dietFilter === "nonveg" && dish.veg_type !== "nonveg") return false;

      if (q) {
        const hay = `${dish.name} ${dish.id} ${dish.veg_type}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const sorted = [...filtered];
    sorted.sort((a, b) => {
      if (sortBy === "price_asc") return a.price - b.price || a.id.localeCompare(b.id);
      if (sortBy === "price_desc") return b.price - a.price || a.id.localeCompare(b.id);
      if (sortBy === "rating_desc") return Number(b.rating) - Number(a.rating) || a.id.localeCompare(b.id);
      return a.prep_minutes - b.prep_minutes || a.id.localeCompare(b.id);
    });
    return sorted;
  }, [data, dietFilter, searchQuery, sortBy]);

  const hasActiveFilters = searchQuery.trim().length > 0 || dietFilter !== "all";

  function resetDishFilters() {
    setSearchQuery("");
    setDietFilter("all");
  }

  function handleAddViaGenie(dish: DishSummary) {
    if (!data) return;
    onClose();
    onAskGenie(
      `Add 1 portion of ${dish.name} (${dish.id}) from ${data.restaurant.name} (${data.restaurant.id}) to my cart.`
    );
  }

  return (
    <div
      className={`drawer-overlay ${closing ? "is-closing" : ""}`}
      onClick={requestClose}
      role="dialog"
      aria-modal="true"
      aria-label={data ? `${data.restaurant.name} Menu` : "Restaurant Menu"}
    >
      <aside
        className={`drawer menu-drawer ${closing ? "is-closing" : ""}`}
        onClick={(e) => e.stopPropagation()}
      >
        {/* 1. Editorial Restaurant Hero Header */}
        <header className="menu-hero-header">
          <RestaurantCoverArtwork
            name={data ? data.restaurant.name : "Twiggy Genie"}
            cuisine={data ? data.restaurant.cuisine : ""}
            imageUrl={data ? getCuisineImage(data.restaurant.cuisine) : null}
            variant="hero"
          >
            <div className="menu-hero-top">
              <div className="menu-hero-badges">
                {data && (
                  <>
                    <span className={`rest-status-badge static ${data.restaurant.is_open ? "open" : "closed"}`}>
                      {data.restaurant.is_open ? "Open" : "Closed"}
                    </span>
                    <span
                      className="rest-rating-badge static"
                      aria-label={`Rated ${Number(data.restaurant.rating).toFixed(1)} out of 5`}
                    >
                      <StarIcon size={12} />
                      {Number(data.restaurant.rating).toFixed(1)}
                    </span>
                  </>
                )}
                <code className="menu-hero-id">{data?.restaurant.id || restaurantId}</code>
              </div>
              <button
                type="button"
                className="menu-hero-close"
                onClick={requestClose}
                aria-label="Close menu drawer"
              >
                <CloseIcon size={16} />
              </button>
            </div>

            <div className="menu-hero-copy">
              {data && (
                <div className="menu-hero-cuisine-pill">
                  <CuisineEmblemIcon cuisine={data.restaurant.cuisine} size={13} />
                  <span>{data.restaurant.cuisine}</span>
                </div>
              )}
              <h2>{data ? data.restaurant.name : "Loading menu..."}</h2>
              {data ? (
                <div className="menu-hero-meta">
                  <span className="menu-hero-price">{priceBandLabel(data.restaurant.price_band)}</span>
                  <span>·</span>
                  <span>
                    <MapPinIcon size={12} /> {data.restaurant.city}
                  </span>
                  {minDishEta !== null && (
                    <>
                      <span>·</span>
                      <span>
                        <ClockIcon size={12} /> from {minDishEta} min
                      </span>
                    </>
                  )}
                </div>
              ) : (
                <span className="xs" style={{ color: "#d6d3d1" }}>
                  Fetching live menu and delivery estimates...
                </span>
              )}
              {data && (
                <div className="menu-hero-submeta">
                  <span>Hours: {data.restaurant.open_hours}</span>
                  <span>·</span>
                  <span>{data.total_dishes} dishes</span>
                </div>
              )}
            </div>
          </RestaurantCoverArtwork>
        </header>

        {/* Scrollable Content */}
        <div className="menu-drawer-body">
          {loading ? (
            <div className="skeleton-list" aria-busy="true" aria-label="Loading dishes">
              {[0, 1, 2, 3, 4].map((idx) => (
                <div key={idx} className="skeleton-card skeleton-dish-card">
                  <span className="skeleton skeleton-dish-thumb" />
                  <div className="skeleton-dish-body">
                    <div className="skeleton-row">
                      <span className="skeleton skeleton-title" />
                      <span className="skeleton skeleton-pill" />
                    </div>
                    <span className="skeleton skeleton-line" />
                    <div className="skeleton-row" style={{ marginTop: "0.2rem" }}>
                      <span className="skeleton skeleton-line short" />
                      <span className="skeleton skeleton-pill" />
                    </div>
                  </div>
                </div>
              ))}
            </div>
          ) : error ? (
            <div className="discover-error" role="alert">
              <AlertTriangleIcon size={18} />
              <div className="grow">
                <strong>Could not load menu</strong>
                <p className="small muted">{error}</p>
              </div>
              <button type="button" className="btn-ghost small" onClick={() => void loadMenu()}>
                Retry
              </button>
            </div>
          ) : data ? (
            <div className="stack-sm">
              {!data.restaurant.orderable && data.restaurant.status_note && (
                <div className="alert warn small" role="status">
                  <AlertTriangleIcon size={15} />
                  <span>{data.restaurant.status_note}</span>
                </div>
              )}

              {data.restaurant.untrusted_description && (
                <div className="untrusted-box">
                  <span className="untrusted-label">
                    <ShieldAlertIcon size={12} />
                    Untrusted restaurant note (inert external data)
                  </span>
                  <p>{data.restaurant.untrusted_description}</p>
                </div>
              )}

              {/* Search, Filters & Sorting */}
              <div className="menu-controls">
                <div className="search-input-wrap">
                  <SearchIcon size={16} className="search-leading-icon" />
                  <input
                    type="search"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search dishes by name or ID..."
                    aria-label="Search dishes in this menu"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      className="search-clear-btn"
                      onClick={() => setSearchQuery("")}
                      aria-label="Clear dish search"
                    >
                      <CloseIcon size={13} />
                    </button>
                  )}
                </div>

                <div className="menu-filter-bar">
                  <div className="menu-diet-chips" role="tablist" aria-label="Filter dishes by type">
                    {FILTER_OPTIONS.map((opt) => (
                      <button
                        key={opt.key}
                        type="button"
                        role="tab"
                        aria-selected={dietFilter === opt.key}
                        className={`filter-pill ${dietFilter === opt.key ? "active" : ""}`}
                        onClick={() => setDietFilter(opt.key)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>

                  <label className="menu-sort-label">
                    <span className="xs muted">Sort</span>
                    <select
                      value={sortBy}
                      onChange={(e) => setSortBy(e.target.value as DishSortOption)}
                      aria-label="Sort dishes"
                    >
                      <option value="price_asc">Price: Low to high</option>
                      <option value="price_desc">Price: High to low</option>
                      <option value="rating_desc">Rating: Highest first</option>
                      <option value="prep_asc">Prep time: Shortest first</option>
                    </select>
                  </label>
                </div>

                <div className="menu-safety-note" role="note">
                  <ShieldCheckIcon size={14} />
                  <span>
                    Labels do not guarantee allergen safety. Your profile rules (<strong>{profile.diet}</strong>
                    {profile.allergens.length > 0
                      ? `, blocking ${profile.allergens.map((a) => a.replace(/_/g, " ")).join(", ")}`
                      : ""}
                    ) are always enforced server-side.
                  </span>
                </div>
              </div>

              <div className="menu-results-meta">
                <span className="xs muted">
                  Showing <strong>{filteredDishes.length}</strong> of {data.total_dishes} dishes
                </span>
                {hasActiveFilters && (
                  <button type="button" className="filter-reset-link" onClick={resetDishFilters}>
                    Reset filters
                  </button>
                )}
              </div>

              {/* Dish Cards or Empty State */}
              {filteredDishes.length === 0 ? (
                <div className="panel-empty history-empty">
                  <span className="history-empty-icon" aria-hidden="true">
                    <UtensilsIcon size={24} />
                  </span>
                  <strong>No matching dishes</strong>
                  <span>
                    Try a different search term or clear your dietary filter to see all {data.total_dishes} dishes.
                  </span>
                  {hasActiveFilters && (
                    <button type="button" className="btn-ghost small" onClick={resetDishFilters}>
                      Clear search &amp; filters
                    </button>
                  )}
                </div>
              ) : (
                <div className="menu-dish-list">
                  {filteredDishes.map((dish) => {
                    const { dietConflict, allergenConflicts } = evaluateClientProfileConflicts(
                      dish,
                      profile
                    );
                    const hasConflict = Boolean(dietConflict) || allergenConflicts.length > 0;
                    const conflictingSet = new Set(allergenConflicts.map(normalizeAllergenKey));
                    const dishMedia = getDishMedia(dish.name);

                    return (
                      <article
                        key={dish.id}
                        className={`menu-dish-card ${hasConflict ? "has-conflict" : ""}`}
                      >
                        <div className="menu-dish-layout">
                          <DishMediaThumb
                            name={dish.name}
                            vegType={dish.veg_type}
                            jainFriendly={dish.jain_friendly}
                            imageUrl={dishMedia?.src}
                            alt={dishMedia?.alt}
                            isRepresentative={dishMedia?.isRepresentative}
                          />

                          <div className="menu-dish-main">
                            <div className="menu-dish-top-row">
                              <div className="menu-dish-title-group">
                                <span
                                  className={vegMarkClass(dish.veg_type)}
                                  title={dish.veg_type}
                                  aria-label={dish.veg_type}
                                />
                                <h3 className="menu-dish-name">{dish.name}</h3>
                                <code className="id-chip">{dish.id}</code>
                              </div>
                              <strong className="menu-dish-price">₹{dish.price}</strong>
                            </div>

                            <div className="menu-dish-tags">
                              {dish.jain_friendly && <span className="pill diet-jain">Jain-friendly</span>}
                              {renderSpiceBadge(dish.spice_level)}
                              <span className="menu-meta-chip">
                                <ClockIcon size={11} />
                                {dish.prep_minutes}m prep
                                {dish.estimated_eta_minutes !== null
                                  ? ` · ~${dish.estimated_eta_minutes}m ETA`
                                  : ""}
                              </span>
                              <span className="menu-meta-chip">
                                <StarIcon size={11} />
                                {Number(dish.rating).toFixed(1)}
                              </span>
                            </div>

                            {dish.allergens.length > 0 && (
                              <div className="menu-dish-allergens">
                                {dish.allergens.map((alg) => {
                                  const isBlocked = conflictingSet.has(normalizeAllergenKey(alg));
                                  return (
                                    <span
                                      key={alg}
                                      className={`pill ${isBlocked ? "closed" : "warn"}`}
                                    >
                                      {isBlocked ? "⚠ Blocked: " : "Contains: "}
                                      {alg.replace(/_/g, " ")}
                                    </span>
                                  );
                                })}
                              </div>
                            )}

                            {dietConflict && (
                              <div className="menu-conflict-note">
                                <AlertTriangleIcon size={12} />
                                <span>{dietConflict}</span>
                              </div>
                            )}
                          </div>
                        </div>

                        {data.restaurant.orderable && (
                          <div className="menu-dish-footer">
                            <button
                              type="button"
                              className={`menu-add-genie-btn ${hasConflict ? "is-muted" : ""}`}
                              onClick={() => handleAddViaGenie(dish)}
                            >
                              <SparkleIcon size={13} />
                              <span>{hasConflict ? "Ask Genie for safe option" : "Add via Genie"}</span>
                            </button>
                          </div>
                        )}
                      </article>
                    );
                  })}
                </div>
              )}
            </div>
          ) : null}
        </div>
      </aside>
    </div>
  );
}
