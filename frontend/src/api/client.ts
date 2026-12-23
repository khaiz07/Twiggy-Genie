import type {
  CartResponse,
  ChatMessage,
  ChatSession,
  Diet,
  OrderPreviewResponse,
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
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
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
    try {
      const body = await resp.json();
      if (body?.error?.code) code = body.error.code;
      if (body?.error?.message) message = body.error.message;
    } catch {
      // keep fallback message
    }
    throw new ApiError(resp.status, code, message);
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
  evalToken(payload: { diet: Diet; allergens: string[]; city: string; budget?: number | null }) {
    return apiFetch<{ token: string }>(
      "/api/eval/token",
      { method: "POST", body: JSON.stringify(payload) },
      null
    );
  },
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
