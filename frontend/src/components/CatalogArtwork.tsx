import { useEffect, useState, type ReactNode } from "react";
import { FlameIcon, LeafIcon, UtensilsIcon } from "./Icons";

export function cuisineTone(cuisine: string): string {
  const c = cuisine.toLowerCase();
  if (c.includes("south") || c.includes("tiffin")) return "tone-espresso";
  if (c.includes("north") || c.includes("mughlai") || c.includes("biryani")) return "tone-tangerine";
  if (c.includes("dessert") || c.includes("bakery") || c.includes("cafe")) return "tone-cocoa";
  if (c.includes("chinese") || c.includes("asian")) return "tone-amber";
  if (c.includes("healthy") || c.includes("salad")) return "tone-sage";
  if (c.includes("street") || c.includes("chaat") || c.includes("seafood")) return "tone-rust";
  return "tone-parchment";
}

export function CuisineEmblemIcon({ cuisine, size = 15 }: { cuisine: string; size?: number }) {
  const c = cuisine.toLowerCase();
  if (c.includes("healthy") || c.includes("veg") || c.includes("salad")) return <LeafIcon size={size} />;
  if (c.includes("biryani") || c.includes("north") || c.includes("street") || c.includes("chaat")) {
    return <FlameIcon size={size} />;
  }
  return <UtensilsIcon size={size} />;
}

export function restaurantMonogram(name: string): string {
  const words = name
    .replace(/[^a-zA-Z0-9\s]/g, " ")
    .split(/\s+/)
    .filter(Boolean);
  if (words.length === 0) return "TG";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return `${words[0][0]}${words[1][0]}`.toUpperCase();
}

function EditorialPattern({ variant }: { variant: "card" | "hero" }) {
  const isHero = variant === "hero";
  return (
    <svg
      className="catalog-cover-pattern"
      viewBox="0 0 360 160"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden="true"
    >
      <circle cx={isHero ? 305 : 292} cy={isHero ? 26 : 32} r={isHero ? 112 : 94} fill="none" stroke="currentColor" strokeOpacity="0.11" strokeWidth="1.2" />
      <circle cx={isHero ? 305 : 292} cy={isHero ? 26 : 32} r={isHero ? 74 : 62} fill="none" stroke="currentColor" strokeOpacity="0.14" strokeWidth="1" strokeDasharray="4 6" />
      <circle cx={isHero ? 305 : 292} cy={isHero ? 26 : 32} r={isHero ? 38 : 30} fill="currentColor" fillOpacity="0.06" />
      <path d="M-20 148 Q 95 96, 190 132 T 390 112" fill="none" stroke="currentColor" strokeOpacity="0.09" strokeWidth="1.2" />
      <path d="M-20 160 Q 110 116, 210 144 T 390 128" fill="none" stroke="currentColor" strokeOpacity="0.06" strokeWidth="1" />
    </svg>
  );
}

interface CoverProps {
  name: string;
  cuisine: string;
  imageUrl?: string | null;
  variant?: "card" | "hero";
  className?: string;
  children?: ReactNode;
}

/**
 * Editorial restaurant cover wrapper.
 * Renders a genuine cover photograph (`loading="lazy"`) only when `imageUrl` is
 * supplied and loads cleanly; otherwise renders a warm tonal placeholder with
 * subtle geometric pattern and restaurant monogram so no broken image icons appear.
 */
export function RestaurantCoverArtwork({
  name,
  cuisine,
  imageUrl,
  variant = "card",
  className = "",
  children,
}: CoverProps) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [imageUrl]);

  const trimmedUrl = imageUrl?.trim() || "";
  const showImage = Boolean(trimmedUrl) && !imgFailed;
  const toneClass = cuisineTone(cuisine);
  const monogram = restaurantMonogram(name);

  return (
    <div
      className={`catalog-cover ${variant === "hero" ? "catalog-cover-hero" : "rest-card-banner"} ${toneClass} ${className}`.trim()}
    >
      {showImage ? (
        <>
          <img
            src={trimmedUrl}
            alt={`${name} cover`}
            className="catalog-cover-img"
            loading="lazy"
            decoding="async"
            onError={() => setImgFailed(true)}
          />
          <span className="catalog-cover-scrim" aria-hidden="true" />
        </>
      ) : (
        <>
          <EditorialPattern variant={variant} />
          <span className="catalog-cover-glow" aria-hidden="true" />
          <span className="catalog-cover-monogram" aria-hidden="true">
            {monogram}
          </span>
        </>
      )}
      <div className="catalog-cover-content">{children}</div>
    </div>
  );
}

interface DishMediaProps {
  name: string;
  vegType: string;
  jainFriendly: boolean;
  imageUrl?: string | null;
  alt?: string;
  isRepresentative?: boolean;
}

/**
 * Consistent 4:3 media slot for menu dish cards.
 * Uses a real dish image only when provided and valid; otherwise displays an
 * honest, dietary-toned editorial emblem tile rather than unrelated stock photos.
 */
export function DishMediaThumb({
  name,
  vegType,
  jainFriendly,
  imageUrl,
  alt,
  isRepresentative = false,
}: DishMediaProps) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [imageUrl]);

  const trimmedUrl = imageUrl?.trim() || "";
  const showImage = Boolean(trimmedUrl) && !imgFailed;
  const normalized = (vegType || "").toLowerCase();

  let tone = "is-veg";
  let label = "Veg";
  let icon = <LeafIcon size={20} />;

  if (jainFriendly && normalized === "veg") {
    tone = "is-jain";
    label = "Jain";
    icon = <LeafIcon size={20} />;
  } else if (normalized === "egg") {
    tone = "is-egg";
    label = "Egg";
    icon = <UtensilsIcon size={19} />;
  } else if (normalized === "nonveg") {
    tone = "is-nonveg";
    label = "Non-veg";
    icon = <FlameIcon size={20} />;
  }

  return (
    <div
      className={`dish-thumb ${tone} ${showImage ? "has-photo" : ""}`.trim()}
      aria-hidden={showImage ? undefined : true}
      title={showImage && isRepresentative ? "Representative photograph" : undefined}
    >
      {showImage ? (
        <>
          <img
            src={trimmedUrl}
            alt={alt || name}
            className="dish-thumb-img"
            loading="lazy"
            decoding="async"
            onError={() => setImgFailed(true)}
          />
          {isRepresentative && (
            <span className="dish-thumb-rep-badge" aria-label="Representative photo">
              Rep.
            </span>
          )}
        </>
      ) : (
        <>
          <span className="dish-thumb-ring" />
          <span className="dish-thumb-icon">{icon}</span>
          <span className="dish-thumb-tag">{label}</span>
        </>
      )}
    </div>
  );
}
