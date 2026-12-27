import type {
  CartResponse,
  ChatMessage,
  OrderPreviewResponse,
  OrderTrackingData,
  ToolTraceItem,
  UserProfile,
} from "../types";

export type SuggestionIcon =
  | "sparkle"
  | "compass"
  | "clock"
  | "utensils"
  | "cart"
  | "receipt"
  | "leaf"
  | "tag"
  | "check";

export interface SuggestedReply {
  id: string;
  label: string;
  prompt: string;
  icon: SuggestionIcon;
}

export interface SuggestionContext {
  messages: ChatMessage[];
  targetMessage: ChatMessage;
  cart: CartResponse | null;
  activePreview: OrderPreviewResponse | null;
  activeOrder: OrderTrackingData | null;
  profile: UserProfile | null;
}

const MAX_SUGGESTIONS = 3;

function normalizePrompt(value: string): string {
  return value.trim().toLowerCase().replace(/\s+/g, " ");
}

function finalizeSuggestions(
  candidates: SuggestedReply[],
  lastUserText: string
): SuggestedReply[] {
  const seen = new Set<string>();
  const lastNorm = normalizePrompt(lastUserText);
  const out: SuggestedReply[] = [];

  for (const item of candidates) {
    const pNorm = normalizePrompt(item.prompt);
    const lNorm = normalizePrompt(item.label);
    if (!pNorm || !lNorm) continue;
    if (seen.has(pNorm) || seen.has(lNorm)) continue;
    if (lastNorm && (pNorm === lastNorm || lNorm === lastNorm)) continue;
    seen.add(pNorm);
    seen.add(lNorm);
    out.push(item);
    if (out.length >= MAX_SUGGESTIONS) break;
  }
  return out;
}

function lastSuccessfulTool(tools: ToolTraceItem[] | null | undefined): ToolTraceItem | null {
  if (!tools || tools.length === 0) return null;
  for (let i = tools.length - 1; i >= 0; i--) {
    const t = tools[i];
    if (t.ok !== false) return t;
  }
  return null;
}

function lastUserPrompt(messages: ChatMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === "user") return messages[i].content;
  }
  return "";
}

/**
 * Derive up to 3 genuinely helpful, state-aware next actions for the latest
 * assistant message. Driven strictly by structured tool metadata, ui_payload,
 * live cart, order preview, active order, and user profile — never prose parsing.
 */
export function buildSuggestedReplies(ctx: SuggestionContext): SuggestedReply[] {
  const { messages, targetMessage, cart, activePreview, activeOrder, profile } = ctx;
  if (targetMessage.role !== "assistant") return [];

  const prevUser = lastUserPrompt(messages);
  const uiType = targetMessage.ui_payload?.type;
  const tools = targetMessage.tool_calls ?? [];
  const lastTool = lastSuccessfulTool(tools);
  const hasCartItems = Boolean(cart && cart.items.length > 0);
  const cartRestaurantOpen = Boolean(cart?.restaurant?.is_open);
  const cartSafe = Boolean(cart && !cart.has_stale_safety_issues);

  const candidates: SuggestedReply[] = [];

  // Stage I — Past-Order Preference Memory ("My Usual")
  if (uiType === "preference_memory") {
    const pm = (targetMessage.ui_payload?.data ?? {}) as {
      has_history?: boolean;
      recommended_dishes?: Array<{
        dish_id?: string;
        dish_name?: string;
        restaurant_id?: string;
        restaurant_name?: string;
        last_quantity?: number;
        eligible_to_add?: boolean;
      }>;
    };
    const eligible = (pm.recommended_dishes ?? []).filter((d) => d.eligible_to_add && d.dish_id && d.dish_name);
    if (eligible.length > 0) {
      const top = eligible[0];
      const qty = Math.max(1, top.last_quantity ?? 1);
      candidates.push({
        id: `usual-add-${top.dish_id}`,
        label: `Add ${top.dish_name}`,
        prompt: `Add ${qty} portion${qty === 1 ? "" : "s"} of ${top.dish_name} (${top.dish_id}) from ${top.restaurant_name} (${top.restaurant_id}) to my cart.`,
        icon: "cart",
      });
      if (top.restaurant_id && top.restaurant_name) {
        candidates.push({
          id: `usual-menu-${top.restaurant_id}`,
          label: `Browse ${top.restaurant_name} menu`,
          prompt: `Show me the menu for ${top.restaurant_name} (${top.restaurant_id})`,
          icon: "utensils",
        });
      }
    } else {
      candidates.push({
        id: "usual-explore",
        label: "Explore restaurants",
        prompt: `Find open restaurants in ${profile?.city || "my city"}`,
        icon: "compass",
      });
    }
    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage F — Active Order Preview (or High-Value Reconfirm)
  if (
    activePreview &&
    !activePreview.stale &&
    (uiType === "order_preview" || uiType === "reconfirm_required")
  ) {
    candidates.push(
      {
        id: "preview-confirm",
        label: "Confirm my order",
        prompt: "Confirm my order",
        icon: "check",
      },
      {
        id: "preview-change-cart",
        label: "Change my cart",
        prompt: "I'd like to change my cart before ordering",
        icon: "cart",
      }
    );
    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage G — Order Placed
  if (uiType === "order_placed") {
    const od = (targetMessage.ui_payload?.data ?? {}) as { order_number?: string; id?: string };
    const orderRef = od.order_number || activeOrder?.order_number || "";
    candidates.push({
      id: "placed-track",
      label: "Track my order",
      prompt: orderRef ? `Track my order ${orderRef}` : "Track my order",
      icon: "clock",
    });
    candidates.push({
      id: "placed-details",
      label: "View order details",
      prompt: orderRef ? `Show me the details of order ${orderRef}` : "Show me my latest order details",
      icon: "receipt",
    });
    candidates.push({
      id: "placed-explore",
      label: "Continue exploring restaurants",
      prompt: `Explore open restaurants in ${profile?.city || "my city"}`,
      icon: "compass",
    });
    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage H — Order Tracking / Cancelled
  if (uiType === "order_tracked" || uiType === "order_cancelled") {
    const td = (targetMessage.ui_payload?.data ?? {}) as {
      order_number?: string;
      status?: string;
    };
    const status = (td.status || activeOrder?.status || "").toUpperCase();
    const orderRef = td.order_number || activeOrder?.order_number || "";
    const isTerminal = status === "DELIVERED" || status === "CANCELLED" || uiType === "order_cancelled";

    if (!isTerminal) {
      candidates.push({
        id: "track-progress",
        label: "Check delivery progress",
        prompt: orderRef ? `Check delivery progress for ${orderRef}` : "Check my delivery progress",
        icon: "clock",
      });
      candidates.push({
        id: "track-details",
        label: "View order details",
        prompt: orderRef ? `Show me the details of order ${orderRef}` : "Show me my order details",
        icon: "receipt",
      });
    }
    candidates.push({
      id: "track-explore",
      label: "Explore restaurants",
      prompt: `Show me open restaurants in ${profile?.city || "my city"}`,
      icon: "compass",
    });
    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage D — Dish Added / Cart Updated
  if (lastTool?.name === "add_to_cart") {
    if (hasCartItems) {
      candidates.push({
        id: "cart-view",
        label: "View my cart",
        prompt: "View my cart",
        icon: "cart",
      });
      if (cartSafe && cartRestaurantOpen) {
        candidates.push({
          id: "cart-preview-quick",
          label: "Preview my order",
          prompt: "Preview my order",
          icon: "receipt",
        });
      }
      if (cart?.restaurant?.name) {
        candidates.push({
          id: "cart-add-more",
          label: "Add another dish",
          prompt: `Show me more qualifying dishes from ${cart.restaurant.name} (${cart.restaurant.id})`,
          icon: "utensils",
        });
      }
    }
    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage E — Cart Review
  if (lastTool?.name === "view_cart") {
    if (hasCartItems) {
      if (cartSafe && cartRestaurantOpen) {
        candidates.push({
          id: "review-preview",
          label: "Preview my order",
          prompt: "Preview my order",
          icon: "receipt",
        });
      }
      if (cart?.restaurant?.name) {
        candidates.push({
          id: "review-add-item",
          label: "Add another item",
          prompt: `Show me qualifying dishes from ${cart.restaurant.name} (${cart.restaurant.id})`,
          icon: "utensils",
        });
      }
      candidates.push({
        id: "review-remove",
        label: "Remove an item",
        prompt: "How do I remove an item from my cart?",
        icon: "cart",
      });
    } else {
      candidates.push({
        id: "empty-cart-explore",
        label: "Explore restaurants",
        prompt: `Find open ${profile?.diet || ""} restaurants in ${profile?.city || "my city"}`.replace(/\s+/g, " "),
        icon: "compass",
      });
    }
    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage B / C — Restaurant Menu (partial vs complete)
  if (lastTool?.name === "get_menu" && lastTool.menu_meta) {
    const mm = lastTool.menu_meta;
    const rid = mm.restaurant_id;
    const rname = mm.restaurant_name || rid;
    const isClosed = mm.is_open === false || mm.orderable === false;

    if (isClosed) {
      candidates.push({
        id: "menu-closed-explore",
        label: "Explore open restaurants",
        prompt: `Find open restaurants in ${profile?.city || "my city"}`,
        icon: "compass",
      });
      return finalizeSuggestions(candidates, prevUser);
    }

    const totalQualifying =
      typeof mm.qualifying_dish_count === "number" ? mm.qualifying_dish_count : mm.total_dishes ?? 0;
    const hasMore = mm.has_more === true && typeof mm.next_offset === "number";
    const remaining = hasMore ? Math.max(0, totalQualifying - (mm.next_offset ?? 0)) : 0;

    if (hasMore && remaining > 0) {
      // Stage B — Partial menu batch
      const nextBatch = Math.min(10, remaining);
      candidates.push({
        id: `menu-next-${rid}-${mm.next_offset}`,
        label: nextBatch === 1 ? "Show the next dish" : `Show the next ${nextBatch} dishes`,
        prompt: `Show the next ${nextBatch} qualifying dishes from ${rname} (${rid})`,
        icon: "utensils",
      });
      if (typeof mm.min_qualifying_price === "number" && mm.min_qualifying_price <= 250) {
        candidates.push({
          id: `menu-under-250-${rid}`,
          label: "Find dishes under ₹250",
          prompt: `Show qualifying dishes under ₹250 from ${rname} (${rid})`,
          icon: "tag",
        });
      }
      if (mm.has_jain_dish && profile?.diet !== "jain") {
        candidates.push({
          id: `menu-jain-${rid}`,
          label: "Show Jain-friendly options",
          prompt: `Show Jain-friendly dishes from ${rname} (${rid})`,
          icon: "leaf",
        });
      }
    } else {
      // Stage C — Complete menu (NEVER suggest showing more)
      if (mm.has_mild_option) {
        candidates.push({
          id: `menu-mild-${rid}`,
          label: "Find something less spicy",
          prompt: `Which qualifying dishes at ${rname} (${rid}) are less spicy?`,
          icon: "sparkle",
        });
      }
      if (typeof mm.min_qualifying_price === "number" && mm.min_qualifying_price <= 200) {
        candidates.push({
          id: `menu-under-200-${rid}`,
          label: "Show dishes under ₹200",
          prompt: `Show qualifying dishes under ₹200 from ${rname} (${rid})`,
          icon: "tag",
        });
      }
      candidates.push({
        id: "menu-other-rest",
        label: "Explore another restaurant",
        prompt: `Find other open restaurants in ${profile?.city || "my city"}`,
        icon: "compass",
      });
    }

    return finalizeSuggestions(candidates, prevUser);
  }

  // Stage A — Restaurant Discovery
  if (lastTool?.name === "search_restaurants" && lastTool.search_meta) {
    const sm = lastTool.search_meta;
    const openRests = (sm.restaurants ?? []).filter((r) => r.is_open !== false && r.id && r.name);
    if (openRests.length === 0) {
      candidates.push({
        id: "search-relax",
        label: "Broaden my search",
        prompt: `Find open ${profile?.diet || ""} restaurants in ${sm.city_used || profile?.city || "my city"}`.replace(/\s+/g, " "),
        icon: "compass",
      });
      return finalizeSuggestions(candidates, prevUser);
    }

    const withEta = openRests.filter((r) => typeof r.estimated_eta_minutes === "number");
    if (withEta.length >= 2) {
      candidates.push({
        id: "search-fastest",
        label: "Find the fastest delivery",
        prompt: "Which of those restaurants has the fastest delivery ETA?",
        icon: "clock",
      });
    }

    const withPrice = openRests.filter((r) => typeof r.min_price === "number");
    if (withPrice.length >= 2) {
      candidates.push({
        id: "search-cheapest",
        label: "Show the cheapest options",
        prompt: "Show me the cheapest qualifying options among those restaurants",
        icon: "tag",
      });
    }

    const top = openRests[0];
    candidates.push({
      id: `search-explore-${top.id}`,
      label: `Explore ${top.name}`,
      prompt: `Show me the menu for ${top.name} (${top.id})`,
      icon: "utensils",
    });

    return finalizeSuggestions(candidates, prevUser);
  }

  // If cart is populated and user is idle after a non-tool reply, offer gentle cart continuity.
  if (hasCartItems && cartSafe && cartRestaurantOpen && !activePreview) {
    candidates.push({
      id: "idle-preview-order",
      label: "Preview my order",
      prompt: "Preview my order",
      icon: "receipt",
    });
    return finalizeSuggestions(candidates, prevUser);
  }

  // Honest zero-suggestion fallback: never show generic filler like "How can I help?".
  return [];
}
