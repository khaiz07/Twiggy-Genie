import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type { RestaurantSearchResponse, RestaurantSummary, UserProfile } from "../types";
import {
  AlertTriangleIcon,
  ArrowRightIcon,
  BrandLogoIcon,
  ClockIcon,
  CloseIcon,
  CompassIcon,
  LeafIcon,
  MapPinIcon,
  SearchIcon,
  ShieldCheckIcon,
  SlidersIcon,
  SparkleIcon,
  StarIcon,
  UtensilsIcon,
} from "./Icons";
import { getCuisineImage } from "../data/foodMedia";
import { CuisineEmblemIcon, RestaurantCoverArtwork } from "./CatalogArtwork";
import MenuDrawer from "./MenuDrawer";
import SmartSuggestions from "./SmartSuggestions";

interface Props {
  profile: UserProfile;
  onOpenChat: (prompt?: string) => void;
}

const HERO_PROMPTS = [
  "Find me vegetarian food under ₹300",
  "Best South Indian restaurants near me",
  "Quick meals arriving within 30 min",
  "Show me the menu for R001",
] as const;

function priceBandLabel(band: number): string {
  const clamped = Math.min(4, Math.max(1, Math.round(band || 1)));
  return "₹".repeat(clamped);
}

export default function DiscoveryView({ profile, onOpenChat }: Props) {
  const [searchText, setSearchText] = useState("");
  const [selectedCuisine, setSelectedCuisine] = useState<string>("ALL");
  const [vegOnly, setVegOnly] = useState(false);
  const [maxPrice, setMaxPrice] = useState<number | undefined>(undefined);
  const [maxEta, setMaxEta] = useState<number | undefined>(undefined);
  const [minRating, setMinRating] = useState<number | undefined>(undefined);

  const [data, setData] = useState<RestaurantSearchResponse | null>(null);
  const [knownCuisines, setKnownCuisines] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [menuRestaurantId, setMenuRestaurantId] = useState<string | null>(null);
  const [heroBgFailed, setHeroBgFailed] = useState(false);

  const catalogRef = useRef<HTMLElement | null>(null);

  const fetchRestaurants = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.searchRestaurants({
        city: profile.city,
        cuisine: selectedCuisine !== "ALL" ? selectedCuisine : undefined,
        veg_only: vegOnly ? true : undefined,
        max_price: maxPrice,
        max_eta: maxEta,
        min_rating: minRating,
        page: 1,
        page_size: 50,
      });
      setData(res);
      if (selectedCuisine === "ALL" && !vegOnly && !maxPrice && !maxEta && !minRating) {
        const unique = Array.from(new Set(res.items.map((r) => r.cuisine))).sort((a, b) =>
          a.localeCompare(b)
        );
        setKnownCuisines(unique);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load restaurants.");
    } finally {
      setLoading(false);
    }
  }, [profile.city, selectedCuisine, vegOnly, maxPrice, maxEta, minRating]);

  useEffect(() => {
    void fetchRestaurants();
  }, [fetchRestaurants]);

  const visibleRestaurants = useMemo<RestaurantSummary[]>(() => {
    const items = data?.items ?? [];
    const q = searchText.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (r) =>
        r.name.toLowerCase().includes(q) ||
        r.cuisine.toLowerCase().includes(q) ||
        r.id.toLowerCase().includes(q)
    );
  }, [data, searchText]);

  const hasActiveFilters =
    searchText.trim().length > 0 ||
    selectedCuisine !== "ALL" ||
    vegOnly ||
    maxPrice !== undefined ||
    maxEta !== undefined ||
    minRating !== undefined;

  function resetFilters() {
    setSearchText("");
    setSelectedCuisine("ALL");
    setVegOnly(false);
    setMaxPrice(undefined);
    setMaxEta(undefined);
    setMinRating(undefined);
  }

  function scrollToCatalog() {
    catalogRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  return (
    <div className="discovery-page">
      {/* 1. Hero Section — Playful AI Food Concierge */}
      <section className="hero-section" aria-label="Twiggy Genie Home">
        <div className="hero-bg-layer" aria-hidden="true">
          {!heroBgFailed && (
            <img
              src="/images/cuisines/biryani.webp"
              alt=""
              className="hero-bg-photo"
              loading="eager"
              decoding="async"
              onError={() => setHeroBgFailed(true)}
            />
          )}
          <span className="hero-bg-scrim" />
          <span className="hero-gold-glow" />
          <div className="hero-steam-group">
            <span className="hero-steam-plume s1" />
            <span className="hero-steam-plume s2" />
            <span className="hero-steam-plume s3" />
          </div>
          <div className="hero-sparkles">
            <span className="hero-sparkle sp1" />
            <span className="hero-sparkle sp2" />
            <span className="hero-sparkle sp3" />
            <span className="hero-sparkle sp4" />
            <span className="hero-sparkle sp5" />
          </div>
        </div>

        <div className="hero-copy">
          <div className="hero-kicker">
            <span className="hero-live-dot" aria-hidden="true" />
            <span>AI Dining Concierge · {profile.city}</span>
          </div>

          <h1 className="hero-title">
            Crave it. Ask <span className="hero-accent">Genie</span>. Safely delivered.
          </h1>

          <p className="hero-subtitle">
            Discover top-rated restaurants in <strong>{profile.city}</strong> with real qualifying-dish ETAs, strict{" "}
            <strong>{profile.diet}</strong> &amp; allergen protection enforced server-side, and effortless checkout.
          </p>

          <div className="hero-actions">
            <button type="button" className="hero-cta-primary" onClick={() => onOpenChat()}>
              <SparkleIcon size={17} />
              <span>Ask Genie</span>
              <ArrowRightIcon size={15} />
            </button>
            <button type="button" className="hero-cta-secondary" onClick={scrollToCatalog}>
              <CompassIcon size={16} />
              <span>Explore Restaurants</span>
            </button>
          </div>

          <div className="hero-prompts" aria-label="Example food prompts">
            <span className="hero-prompts-label">Try asking Genie:</span>
            <div className="hero-prompts-list">
              {HERO_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="hero-prompt-chip"
                  onClick={() => onOpenChat(prompt)}
                >
                  <SparkleIcon size={12} />
                  <span>{prompt}</span>
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="hero-showcase" aria-hidden="true">
          <div className="hero-orb-card">
            <div className="hero-orb-emblem">
              <span className="hero-orb-glow" />
              <span className="hero-orb-core">
                <BrandLogoIcon size={34} />
              </span>
            </div>
            <div className="hero-orb-label">Twiggy Genie</div>
            <div className="hero-orb-sub">Verified MCP Ordering</div>

            <div className="hero-trust-pills">
              <span>
                <ShieldCheckIcon size={12} />
                {profile.diet} safe
              </span>
              <span>
                <MapPinIcon size={12} />
                {profile.city}
              </span>
              <span>
                <ClockIcon size={12} />
                Real ETAs
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* Smart Suggestions — Time-of-day & Weather-aware */}
      <SmartSuggestions profile={profile} onAskGenie={onOpenChat} />

      {/* 2. Prominent Search Experience & Filters */}
      <section className="discover-section" id="discover-restaurants" ref={catalogRef}>
        <div className="discover-header">
          <div>
            <h2 className="discover-title">Explore Restaurants in {profile.city}</h2>
            <p className="small muted">
              {data
                ? `${visibleRestaurants.length} open ${visibleRestaurants.length === 1 ? "restaurant" : "restaurants"} matching your preferences`
                : "Finding open restaurants near you..."}
            </p>
          </div>
        </div>

        <div className="discover-search-bar">
          <div className="search-input-wrap">
            <SearchIcon size={18} className="search-leading-icon" />
            <input
              type="search"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder={`Search restaurants or cuisines in ${profile.city}...`}
              aria-label="Search restaurants or cuisines"
            />
            {searchText && (
              <button
                type="button"
                className="search-clear-btn"
                onClick={() => setSearchText("")}
                aria-label="Clear search"
              >
                <CloseIcon size={14} />
              </button>
            )}
          </div>

          <div className="quick-filters" aria-label="Quick restaurant filters">
            <span className="filters-icon-label">
              <SlidersIcon size={14} />
              Filters
            </span>
            <button
              type="button"
              className={`filter-pill ${vegOnly ? "active" : ""}`}
              aria-pressed={vegOnly}
              onClick={() => setVegOnly((v) => !v)}
            >
              <LeafIcon size={13} />
              Veg Friendly
            </button>
            <button
              type="button"
              className={`filter-pill ${maxPrice === 300 ? "active" : ""}`}
              aria-pressed={maxPrice === 300}
              onClick={() => setMaxPrice((p) => (p === 300 ? undefined : 300))}
            >
              Under ₹300
            </button>
            <button
              type="button"
              className={`filter-pill ${maxEta === 30 ? "active" : ""}`}
              aria-pressed={maxEta === 30}
              onClick={() => setMaxEta((e) => (e === 30 ? undefined : 30))}
            >
              <ClockIcon size={13} />
              ≤ 30 min
            </button>
            <button
              type="button"
              className={`filter-pill ${minRating === 4 ? "active" : ""}`}
              aria-pressed={minRating === 4}
              onClick={() => setMinRating((r) => (r === 4 ? undefined : 4))}
            >
              <StarIcon size={12} />
              4.0+ Rated
            </button>
            {hasActiveFilters && (
              <button type="button" className="filter-reset-link" onClick={resetFilters}>
                Clear all
              </button>
            )}
          </div>
        </div>

        {/* 3. Cuisine Discovery Strip */}
        {knownCuisines.length > 0 && (
          <div className="cuisine-strip" role="tablist" aria-label="Browse by cuisine">
            <button
              type="button"
              role="tab"
              aria-selected={selectedCuisine === "ALL"}
              className={`cuisine-chip ${selectedCuisine === "ALL" ? "active" : ""}`}
              onClick={() => setSelectedCuisine("ALL")}
            >
              <CompassIcon size={14} />
              <span>All Cuisines</span>
            </button>
            {knownCuisines.map((c) => {
              const active = selectedCuisine === c;
              return (
                <button
                  key={c}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className={`cuisine-chip ${active ? "active" : ""}`}
                  onClick={() => setSelectedCuisine(active ? "ALL" : c)}
                >
                  <CuisineEmblemIcon cuisine={c} size={15} />
                  <span>{c}</span>
                </button>
              );
            })}
          </div>
        )}

        {/* Error state */}
        {error && (
          <div className="discover-error" role="alert">
            <AlertTriangleIcon size={18} />
            <div className="grow">
              <strong>Could not load restaurants</strong>
              <p className="small muted">{error}</p>
            </div>
            <button type="button" className="btn-ghost small" onClick={() => void fetchRestaurants()}>
              Retry
            </button>
          </div>
        )}

        {/* Loading skeletons */}
        {loading ? (
          <div className="restaurant-grid" aria-busy="true" aria-label="Loading restaurants">
            {[0, 1, 2, 3, 4, 5].map((idx) => (
              <div key={idx} className="rest-skeleton-card">
                <div className="skeleton rest-skeleton-banner" />
                <div className="rest-skeleton-body">
                  <div className="skeleton-row">
                    <span className="skeleton skeleton-title" />
                    <span className="skeleton skeleton-pill" />
                  </div>
                  <span className="skeleton skeleton-line short" />
                  <div className="skeleton-row" style={{ marginTop: "0.35rem" }}>
                    <span className="skeleton skeleton-line short" />
                    <span className="skeleton skeleton-pill" />
                  </div>
                </div>
              </div>
            ))}
          </div>
        ) : visibleRestaurants.length === 0 ? (
          <div className="discover-empty">
            <span className="discover-empty-icon" aria-hidden="true">
              <SearchIcon size={26} />
            </span>
            <h3>No matching restaurants found</h3>
            <p className="small muted">
              Try relaxing your cuisine, price, or ETA filters — or ask Genie to find the closest safe alternatives in {profile.city}.
            </p>
            <div className="row-actions" style={{ justifyContent: "center" }}>
              {hasActiveFilters && (
                <button type="button" className="btn-ghost" onClick={resetFilters}>
                  Reset Filters
                </button>
              )}
              <button
                type="button"
                className="btn-primary"
                onClick={() =>
                  onOpenChat(
                    searchText.trim()
                      ? `Find me safe alternatives matching "${searchText.trim()}" in ${profile.city}`
                      : `Recommend the best safe restaurants for my profile in ${profile.city}`
                  )
                }
              >
                <SparkleIcon size={14} />
                Ask Genie Instead
              </button>
            </div>
          </div>
        ) : (
          <div className="restaurant-grid">
            {visibleRestaurants.map((rest, idx) => (
              <article
                key={rest.id}
                className="rest-card"
                style={{ animationDelay: `${Math.min(idx, 8) * 30}ms` }}
              >
                <RestaurantCoverArtwork
                  name={rest.name}
                  cuisine={rest.cuisine}
                  imageUrl={getCuisineImage(rest.cuisine)}
                  variant="card"
                >
                  <div className="rest-banner-top">
                    <span className={`rest-status-badge static ${rest.is_open ? "open" : "closed"}`}>
                      {rest.is_open ? "Open" : "Closed"}
                    </span>
                    <span
                      className="rest-rating-badge static"
                      aria-label={`Rated ${Number(rest.rating).toFixed(1)} out of 5`}
                    >
                      <StarIcon size={12} />
                      {Number(rest.rating).toFixed(1)}
                    </span>
                  </div>
                  <div className="rest-banner-bottom">
                    <span className="rest-banner-emblem" aria-hidden="true">
                      <CuisineEmblemIcon cuisine={rest.cuisine} size={16} />
                    </span>
                    <span className="rest-banner-cuisine">{rest.cuisine}</span>
                  </div>
                </RestaurantCoverArtwork>

                <div className="rest-card-body">
                  <div className="rest-card-title-row">
                    <h3 className="rest-card-name">{rest.name}</h3>
                    <span className="rest-price-band" title={`Price band ${rest.price_band} of 4`}>
                      {priceBandLabel(rest.price_band)}
                    </span>
                  </div>

                  <p className="rest-card-sub">
                    <MapPinIcon size={12} />
                    <span>{rest.city}</span>
                    <span>·</span>
                    <span>{rest.open_hours}</span>
                  </p>

                  <div className="rest-card-metrics">
                    <span className="rest-metric">
                      <strong>From ₹{rest.min_price}</strong>
                    </span>
                    <span className="rest-metric-dot" aria-hidden="true" />
                    <span className="rest-metric">
                      <ClockIcon size={12} />
                      <span>
                        {rest.estimated_eta_minutes !== null
                          ? `${rest.estimated_eta_minutes} min`
                          : "ETA N/A"}
                      </span>
                    </span>
                    <span className="rest-metric-dot" aria-hidden="true" />
                    <span className="rest-metric muted">
                      {rest.qualifying_dish_count ?? rest.dish_count} dishes
                    </span>
                  </div>

                  <div className="rest-card-actions">
                    <button
                      type="button"
                      className="btn-primary rest-view-menu-btn"
                      onClick={() => setMenuRestaurantId(rest.id)}
                    >
                      <UtensilsIcon size={14} />
                      View Menu
                    </button>
                    <button
                      type="button"
                      className="btn-ghost small"
                      onClick={() =>
                        onOpenChat(`Show me the best dishes from ${rest.name} (${rest.id})`)
                      }
                    >
                      <SparkleIcon size={13} />
                      Ask Genie
                    </button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      {menuRestaurantId && (
        <MenuDrawer
          restaurantId={menuRestaurantId}
          profile={profile}
          onAskGenie={(prompt) => {
            setMenuRestaurantId(null);
            onOpenChat(prompt);
          }}
          onClose={() => setMenuRestaurantId(null)}
        />
      )}
    </div>
  );
}
