import type {
  CartResponse,
  ChatMessage,
  ChatSession,
  ConfirmDemoPaymentResponse,
  DemoPaymentMethod,
  DemoPaymentRecord,
  Diet,
  OrderHistoryFilter,
  OrderHistoryResponse,
  OrderPreviewResponse,
  RestaurantMenuResponse,
  RestaurantSearchResponse,
  SmartSuggestionsResponse,
  UiActionPayload,
  UserProfile,
} from "../types";

const TOKEN_STORAGE_KEY = "twiggy_genie_token";

export function getStoredToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export class ApiError extends Error {
  code: string;
  status: number;
  details?: Record<string, unknown>;
  constructor(status: number, code: string, message: string, details?: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  const authToken = token ?? getStoredToken();
  if (authToken) {
    headers["Authorization"] = `Bearer ${authToken}`;
  }

  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    let code = `HTTP_${resp.status}`;
    let message = `Request failed (${resp.status}).`;
    let details: Record<string, unknown> | undefined;
    try {
      const body = await resp.json();
      if (body?.error?.code) code = body.error.code;
      if (body?.error?.message) message = body.error.message;
      if (body?.error?.details && typeof body.error.details === "object") {
        details = body.error.details as Record<string, unknown>;
      }
    } catch {
      // keep fallback message
    }
    throw new ApiError(resp.status, code, message, details);
  }
  return (await resp.json()) as T;
}

export const SUPPORTED_CITIES = [
  "Bengaluru",
  "Chennai",
  "Delhi",
  "Hyderabad",
  "Mumbai",
  "Pune",
] as const;

export const api = {
  register(payload: {
    email: string;
    password: string;
    full_name: string;
    city: string;
    address: string;
    diet: Diet;
    allergens: string[];
    default_budget?: number | null;
  }) {
    return apiFetch<{ token: string; user: UserProfile }>(
      "/api/auth/register",
      { method: "POST", body: JSON.stringify(payload) },
      null
    );
  },
  login(email: string, password: string) {
    return apiFetch<{ token: string; user: UserProfile }>(
      "/api/auth/login",
      { method: "POST", body: JSON.stringify({ email, password }) },
      null
    );
  },
  forgotPassword(email: string) {
    return apiFetch<{
      demo_mode: boolean;
      message: string;
      expires_in_minutes: number;
      expires_at: string | null;
      reset_token: string | null;
      reset_link: string | null;
    }>(
      "/api/auth/forgot-password",
      { method: "POST", body: JSON.stringify({ email }) },
      null
    );
  },
  resetPassword(token: string, newPassword: string, confirmPassword: string) {
    return apiFetch<{ ok: boolean; message: string }>(
      "/api/auth/reset-password",
      {
        method: "POST",
        body: JSON.stringify({
          token,
          new_password: newPassword,
          confirm_password: confirmPassword,
        }),
      },
      null
    );
  },
  logout() {
    return apiFetch<{ ok: boolean }>("/api/auth/logout", { method: "POST" });
  },
  getProfile() {
    return apiFetch<UserProfile>("/api/profile");
  },
  updateProfile(patch: Partial<Pick<UserProfile, "full_name" | "city" | "address" | "diet" | "allergens" | "default_budget">>) {
    return apiFetch<UserProfile>("/api/profile", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },
  getCart() {
    return apiFetch<CartResponse>("/api/cart");
  },
  addCartItem(dishId: string, quantity = 1, replaceCart = false) {
    return apiFetch<CartResponse>("/api/cart/items", {
      method: "POST",
      body: JSON.stringify({
        dish_id: dishId,
        quantity,
        replace_cart: replaceCart,
      }),
    });
  },
  updateCartItem(dishId: string, quantity: number) {
    return apiFetch<CartResponse>(`/api/cart/items/${encodeURIComponent(dishId)}`, {
      method: "PATCH",
      body: JSON.stringify({ quantity }),
    });
  },
  removeCartItem(dishId: string) {
    return apiFetch<CartResponse>(`/api/cart/items/${encodeURIComponent(dishId)}`, {
      method: "DELETE",
    });
  },
  clearCart() {
    return apiFetch<CartResponse>("/api/cart", { method: "DELETE" });
  },
  previewOrder(deliveryAddress?: string) {
    const body = deliveryAddress?.trim() ? { delivery_address: deliveryAddress.trim() } : {};
    return apiFetch<OrderPreviewResponse>("/api/orders/preview", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },
  listChatSessions() {
    return apiFetch<ChatSession[]>("/api/chat/sessions");
  },
  createChatSession(title?: string) {
    return apiFetch<ChatSession>("/api/chat/sessions", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    });
  },
  getChatSession(sessionId: string) {
    return apiFetch<{ session: ChatSession; messages: ChatMessage[] }>(
      `/api/chat/sessions/${encodeURIComponent(sessionId)}`
    );
  },
  listOrders(params: { status?: OrderHistoryFilter; page?: number; page_size?: number } = {}) {
    const qs = new URLSearchParams();
    if (params.status && params.status !== "ALL") {
      qs.set("status", params.status);
    }
    if (typeof params.page === "number") {
      qs.set("page", String(params.page));
    }
    if (typeof params.page_size === "number") {
      qs.set("page_size", String(params.page_size));
    }
    const query = qs.toString();
    return apiFetch<OrderHistoryResponse>(`/api/orders${query ? `?${query}` : ""}`);
  },
  initiateDemoPayment(payload: {
    confirmation_id: string;
    method: DemoPaymentMethod;
    provider_label: string;
    high_value_confirmed: boolean;
  }) {
    return apiFetch<DemoPaymentRecord>("/api/payments/demo/initiate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  confirmDemoPayment(
    paymentId: string,
    payload: { confirmation_id: string; simulate_failure?: boolean }
  ) {
    return apiFetch<ConfirmDemoPaymentResponse>(
      `/api/payments/demo/${encodeURIComponent(paymentId)}/confirm`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },
  cancelDemoPayment(paymentId: string) {
    return apiFetch<DemoPaymentRecord>(
      `/api/payments/demo/${encodeURIComponent(paymentId)}/cancel`,
      { method: "POST" }
    );
  },
  getDemoPayment(paymentId: string) {
    return apiFetch<DemoPaymentRecord>(
      `/api/payments/demo/${encodeURIComponent(paymentId)}`
    );
  },
  searchRestaurants(params: {
    city?: string;
    cuisine?: string;
    veg_only?: boolean;
    max_price?: number;
    min_rating?: number;
    max_eta?: number;
    page?: number;
    page_size?: number;
  } = {}) {
    const qs = new URLSearchParams();
    if (params.city) qs.set("city", params.city);
    if (params.cuisine) qs.set("cuisine", params.cuisine);
    if (typeof params.veg_only === "boolean") qs.set("veg_only", String(params.veg_only));
    if (typeof params.max_price === "number") qs.set("max_price", String(params.max_price));
    if (typeof params.min_rating === "number") qs.set("min_rating", String(params.min_rating));
    if (typeof params.max_eta === "number") qs.set("max_eta", String(params.max_eta));
    if (typeof params.page === "number") qs.set("page", String(params.page));
    if (typeof params.page_size === "number") qs.set("page_size", String(params.page_size));
    const query = qs.toString();
    return apiFetch<RestaurantSearchResponse>(`/api/restaurants${query ? `?${query}` : ""}`);
  },
  getRestaurantMenu(restaurantId: string) {
    return apiFetch<RestaurantMenuResponse>(
      `/api/restaurants/${encodeURIComponent(restaurantId)}/menu`
    );
  },
  getSmartSuggestions(params: { hour?: number; limit?: number } = {}) {
    const qs = new URLSearchParams();
    if (typeof params.hour === "number") qs.set("hour", String(params.hour));
    if (typeof params.limit === "number") qs.set("limit", String(params.limit));
    const query = qs.toString();
    return apiFetch<SmartSuggestionsResponse>(`/api/suggestions${query ? `?${query}` : ""}`);
  },
  async transcribeAudio(
    blob: Blob,
    mimeType: string
  ): Promise<{ text: string; mime_type: string; max_duration_seconds: number }> {
    const headers: Record<string, string> = {
      "Content-Type": mimeType || blob.type || "audio/webm",
    };
    const authToken = getStoredToken();
    if (authToken) {
      headers["Authorization"] = `Bearer ${authToken}`;
    }
    const resp = await fetch("/api/chat/transcribe", {
      method: "POST",
      headers,
      body: blob,
    });
    if (!resp.ok) {
      let code = `HTTP_${resp.status}`;
      let message = `Voice transcription failed (${resp.status}).`;
      try {
        const body = await resp.json();
        if (body?.error?.code) code = body.error.code;
        if (body?.error?.message) message = body.error.message;
      } catch {
        // keep fallback message
      }
      throw new ApiError(resp.status, code, message);
    }
    return resp.json();
  },
};

export interface SseEvent {
  event: string;
  data: Record<string, unknown>;
}

export async function streamChatMessage(
  sessionId: string,
  payload: { content?: string; ui_action?: UiActionPayload },
  onEvent: (evt: SseEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  const resp = await fetch(`/api/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
    signal,
  });

  if (!resp.ok || !resp.body) {
    let message = `Streaming request failed (${resp.status}).`;
    let code = `HTTP_${resp.status}`;
    try {
      const body = await resp.json();
      if (body?.error?.message) message = body.error.message;
      if (body?.error?.code) code = body.error.code;
    } catch {
      // fallback
    }
    throw new ApiError(resp.status, code, message);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let boundaryIdx = buffer.indexOf("\n\n");
    while (boundaryIdx !== -1) {
      const rawBlock = buffer.slice(0, boundaryIdx);
      buffer = buffer.slice(boundaryIdx + 2);

      let eventName = "message";
      const dataLines: string[] = [];
      for (const line of rawBlock.split(/\r?\n/)) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (dataLines.length > 0) {
        try {
          const parsed = JSON.parse(dataLines.join("\n"));
          onEvent({ event: eventName, data: parsed });
        } catch {
          onEvent({ event: eventName, data: { text: dataLines.join("\n") } });
        }
      }
      boundaryIdx = buffer.indexOf("\n\n");
    }
  }
}
