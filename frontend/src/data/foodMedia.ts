/**
 * Local, verified royalty-free food photography registry.
 * All assets live under `frontend/public/images/` (Pexels License; see ATTRIBUTION.md).
 * Unknown cuisines or unphotographed dishes return `null` so `CatalogArtwork`
 * renders its warm editorial fallback without broken images or mismatched photos.
 */

const CUISINE_IMAGE_MAP: Record<string, string> = {
  "south indian": "/images/cuisines/south-indian.webp",
  "north indian": "/images/cuisines/north-indian.webp",
  biryani: "/images/cuisines/biryani.webp",
  chinese: "/images/cuisines/chinese.webp",
  desserts: "/images/cuisines/desserts.webp",
  "street food": "/images/cuisines/street-food.webp",
  healthy: "/images/cuisines/healthy.webp",
  seafood: "/images/cuisines/seafood.webp",
};

export interface DishMediaMatch {
  src: string;
  alt: string;
  /** True when the photograph represents a closely related style rather than the exact variant. */
  isRepresentative?: boolean;
}

const DISH_IMAGE_MAP: Record<string, DishMediaMatch> = {
  // Biryani
  "hyderabadi chicken biryani": {
    src: "/images/dishes/hyderabadi-chicken-biryani.webp",
    alt: "Hyderabadi Chicken Biryani served with herbs",
  },
  "veg dum biryani": {
    src: "/images/dishes/veg-dum-biryani.webp",
    alt: "Vegetarian Dum Biryani served with yogurt",
  },
  "mutton biryani": {
    src: "/images/dishes/mutton-biryani.webp",
    alt: "Mutton Biryani served hot",
  },
  "egg biryani": {
    src: "/images/dishes/egg-biryani.webp",
    alt: "Egg Biryani with sides",
  },

  // Chinese
  "veg hakka noodles": {
    src: "/images/dishes/veg-hakka-noodles.webp",
    alt: "Spicy Indo-Chinese Veg Hakka Noodles",
  },
  "veg manchurian": {
    src: "/images/dishes/veg-manchurian.webp",
    alt: "Indo-Chinese Veg Manchurian",
  },
  "chilli paneer": {
    src: "/images/dishes/chilli-paneer.webp",
    alt: "Spicy Indo-Chinese Chilli Paneer",
  },
  "kung pao chicken": {
    src: "/images/dishes/kung-pao-chicken.webp",
    alt: "Kung Pao Chicken",
  },
  "schezwan fried rice": {
    src: "/images/dishes/fried-rice.webp",
    alt: "Representative vegetable fried rice dish",
    isRepresentative: true,
  },

  // Desserts
  "gulab jamun": {
    src: "/images/dishes/gulab-jamun.webp",
    alt: "Gulab Jamun in syrup",
  },
  "chocolate brownie": {
    src: "/images/dishes/chocolate-brownie.webp",
    alt: "Rich Chocolate Brownie",
  },

  // Healthy
  "quinoa salad": {
    src: "/images/dishes/quinoa-salad.webp",
    alt: "Healthy Quinoa Salad bowl",
  },
  "grilled chicken bowl": {
    src: "/images/dishes/grilled-chicken-bowl.webp",
    alt: "Grilled Chicken salad bowl",
  },
  "millet khichdi": {
    src: "/images/dishes/millet-khichdi.webp",
    alt: "Warm Khichdi bowl with garnish",
    isRepresentative: true,
  },

  // North Indian
  "butter chicken": {
    src: "/images/dishes/butter-chicken.webp",
    alt: "Butter Chicken in creamy tomato sauce",
  },
  "paneer butter masala": {
    src: "/images/dishes/paneer-butter-masala.webp",
    alt: "Paneer Butter Masala curry",
  },
  "kadai paneer": {
    src: "/images/dishes/kadai-paneer.webp",
    alt: "Kadai Paneer served in a traditional kadai",
  },
  "dal makhani": {
    src: "/images/dishes/dal-makhani.webp",
    alt: "Creamy Dal Makhani with butter swirl",
  },
  "chole bhature": {
    src: "/images/dishes/chole-bhature.webp",
    alt: "Representative North Indian chole and flatbread meal",
    isRepresentative: true,
  },
  "aloo paratha": {
    src: "/images/dishes/aloo-paratha.webp",
    alt: "Aloo Paratha with onion rings and mint",
  },
  "rogan josh": {
    src: "/images/dishes/rogan-josh.webp",
    alt: "Rogan Josh lamb curry in a traditional handi",
  },

  // Seafood
  "fish fry": {
    src: "/images/dishes/fish-fry.webp",
    alt: "Traditional Indian Fish Fry",
  },
  "prawn curry": {
    src: "/images/dishes/prawn-curry.webp",
    alt: "Spicy Prawn Curry",
  },
  "crab masala": {
    src: "/images/dishes/crab-masala.webp",
    alt: "Crab Masala curry with lemon",
  },
  "veg thali (coastal)": {
    src: "/images/dishes/veg-thali-coastal.webp",
    alt: "Representative traditional Indian vegetarian thali",
    isRepresentative: true,
  },

  // South Indian
  "masala dosa": {
    src: "/images/dishes/masala-dosa.webp",
    alt: "Crispy Masala Dosa with potato filling and chutney",
  },
  "idli sambar": {
    src: "/images/dishes/idli-sambar.webp",
    alt: "South Indian Idli served with sambar",
  },

  // Street Food
  "pani puri": {
    src: "/images/dishes/pani-puri.webp",
    alt: "Crispy Pani Puri street food snack",
  },
  "pav bhaji": {
    src: "/images/dishes/pav-bhaji.webp",
    alt: "Indian Pav Bhaji with onions and lime",
  },
  "vada pav": {
    src: "/images/dishes/vada-pav.webp",
    alt: "Vada Pav with green chili",
  },
  "bhel puri": {
    src: "/images/dishes/bhel-puri.webp",
    alt: "Bhel Puri snack bowl",
  },
  "chicken kathi roll": {
    src: "/images/dishes/chicken-kathi-roll.webp",
    alt: "Indian Chicken Kathi Rolls with chutney",
  },
  dabeli: {
    src: "/images/dishes/dabeli.webp",
    alt: "Kutchi Dabeli garnished with sev and pomegranate",
  },
};

export function getCuisineImage(cuisine: string | null | undefined): string | null {
  if (!cuisine) return null;
  return CUISINE_IMAGE_MAP[cuisine.trim().toLowerCase()] ?? null;
}

export function normalizeBaseDishName(dishName: string): string {
  return dishName
    .trim()
    .replace(/\s*\((combo|large|regular|special)\)\s*$/i, "")
    .trim()
    .toLowerCase();
}

export function getDishMedia(dishName: string | null | undefined): DishMediaMatch | null {
  if (!dishName) return null;
  return DISH_IMAGE_MAP[normalizeBaseDishName(dishName)] ?? null;
}
