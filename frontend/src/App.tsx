import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, getStoredToken, setStoredToken, streamChatMessage } from "./api/client";
import AuthModal from "./components/AuthModal";
import CartPanel from "./components/CartPanel";
import ChatPanel from "./components/ChatPanel";
import DemoPaymentModal from "./components/DemoPaymentModal";
import DiscoveryView from "./components/DiscoveryView";
import {
  BrandLogoIcon,
  CartIcon,
  ChatIcon,
  CompassIcon,
  HistoryIcon,
  LogOutIcon,
  MapPinIcon,
  PlusIcon,
  ShieldCheckIcon,
  SparkleIcon,
  UserIcon,
} from "./components/Icons";
import OrderHistoryDrawer from "./components/OrderHistoryDrawer";
import OrderTracker from "./components/OrderTracker";
import ProfileDrawer from "./components/ProfileDrawer";
import SwitchRestaurantModal from "./components/SwitchRestaurantModal";
import ToolActivityFeed from "./components/ToolActivityFeed";
import type {
  CartResponse,
  ChatMessage,
  ChatSession,
  OrderPlacedData,
  OrderPreviewResponse,
  OrderTrackingData,
  ReconfirmData,
  RestaurantSwitchConflict,
  ToolTraceItem,
  UiActionPayload,
  UserProfile,
} from "./types";

const RECONFIRM_CANCELLED_MESSAGE =
  "Order confirmation cancelled. Your cart is unchanged. You can preview and checkout whenever you're ready.";
const DISMISSED_PREVIEWS_STORAGE_KEY = "twiggy_genie_dismissed_preview_msgs";
const DEFAULT_THINKING_MESSAGE = "Thinking...";
const TOOL_STATUS_MESSAGES: Record<string, string> = {
  search_restaurants: "Finding the best options for you...",
  get_menu: "Exploring the menu...",
  add_to_cart: "Adding that to your cart...",
  view_cart: "Checking your cart...",
  preview_order: "Preparing your order summary...",
  place_order: "Confirming your order...",
  track_order: "Checking your order status...",
  cancel_order: "Processing your cancellation...",
};

function loadDismissedPreviewMsgIds(): Set<string> {
  try {
    const raw = window.sessionStorage.getItem(DISMISSED_PREVIEWS_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? new Set(parsed.filter((x): x is string => typeof x === "string")) : new Set();
  } catch {
    return new Set();
  }
}

function saveDismissedPreviewMsgId(msgId: string | null): void {
  if (!msgId) return;
  try {
    const current = loadDismissedPreviewMsgIds();
    current.add(msgId);
    const trimmed = Array.from(current).slice(-100);
    window.sessionStorage.setItem(DISMISSED_PREVIEWS_STORAGE_KEY, JSON.stringify(trimmed));
  } catch {
    // ignore storage errors
  }
}

function clearDismissedPreviewMsgIds(): void {
  try {
    window.sessionStorage.removeItem(DISMISSED_PREVIEWS_STORAGE_KEY);
  } catch {
    // ignore storage errors
  }
}

function isPreviewActionable(
  preview: OrderPreviewResponse | null,
  previewMsgId: string | null,
  currentCart: CartResponse | null,
  currentProfile: UserProfile | null,
  dismissedIds: Set<string>,
  nowMs: number
): boolean {
  if (!preview || typeof preview !== "object") return false;
  if (preview.stale === true) return false;
  if (typeof preview.confirmation_id !== "string" || !preview.confirmation_id.startsWith("cfm_")) return false;
  if (previewMsgId && dismissedIds.has(previewMsgId)) return false;
  if (!currentCart || currentCart.items.length <= 0) return false;
  if (typeof preview.cart_version !== "number" || preview.cart_version !== currentCart.version) return false;
  if (!currentProfile || typeof preview.profile_version !== "number" || preview.profile_version !== currentProfile.profile_version) return false;
  const expMs = typeof preview.expires_at === "string" ? Date.parse(preview.expires_at) : NaN;
  if (!Number.isFinite(expMs) || expMs <= nowMs) return false;
  return true;
}

function isReconfirmActionable(
  rc: ReconfirmData | null,
  rcMsgId: string | null,
  preview: OrderPreviewResponse | null,
  currentCart: CartResponse | null,
  currentProfile: UserProfile | null,
  dismissedIds: Set<string>,
  nowMs: number
): boolean {
  if (!rc || !preview) return false;
  if (rc.stale === true) return false;
  if (typeof rc.confirmation_id !== "string" || !rc.confirmation_id.startsWith("cfm_")) return false;
  if (rc.confirmation_id !== preview.confirmation_id) return false;
  if (rcMsgId && dismissedIds.has(rcMsgId)) return false;
  if (!currentCart || currentCart.items.length <= 0) return false;
  if (typeof rc.cart_version === "number" && rc.cart_version !== currentCart.version) return false;
  if (typeof rc.profile_version === "number" && (!currentProfile || rc.profile_version !== currentProfile.profile_version)) return false;
  if (typeof rc.expires_at === "string") {
    const expMs = Date.parse(rc.expires_at);
    if (!Number.isFinite(expMs) || expMs <= nowMs) return false;
  }
  return true;
}

function placedToTracking(data: OrderPlacedData): OrderTrackingData {
  return {
    order_id: data.id,
    order_number: data.order_number,
    status: data.status,
    restaurant_id: data.restaurant_id,
    restaurant_name: data.restaurant_name,
    delivery_address: data.delivery_address,
    total_amount: data.total_amount,
    eta_minutes: data.eta_minutes,
    timeline: [{ from_status: null, to_status: data.status, occurred_at: data.placed_at, source: "order_created" }],
  };
}

function dietPillClass(diet: string): string {
  if (diet === "jain") return "pill diet-jain";
  if (diet === "eggetarian") return "pill diet-egg";
  if (diet === "nonveg") return "pill diet-nonveg";
  return "pill diet-veg";
}

function formatShortDate(iso: string): string {
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return "";
  try {
    return new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  } catch {
    return "";
  }
}

export default function App() {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [initializing, setInitializing] = useState(true);
  const [showProfile, setShowProfile] = useState(false);
  const [showOrderHistory, setShowOrderHistory] = useState(false);
  const [orderHistoryRefreshKey, setOrderHistoryRefreshKey] = useState(0);
  const [paymentContext, setPaymentContext] = useState<{
    preview: OrderPreviewResponse;
    highValueConfirmed: boolean;
  } | null>(null);
  const [workspaceView, setWorkspaceView] = useState<"discover" | "chat">("discover");
  const [mobilePane, setMobilePane] = useState<"chat" | "side">("chat");

  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [toolTrace, setToolTrace] = useState<ToolTraceItem[]>([]);

  const [cart, setCart] = useState<CartResponse | null>(null);
  const [activePreview, setActivePreview] = useState<OrderPreviewResponse | null>(null);
  const [activePreviewMsgId, setActivePreviewMsgId] = useState<string | null>(null);
  const [reconfirm, setReconfirm] = useState<ReconfirmData | null>(null);
  const [activeReconfirmMsgId, setActiveReconfirmMsgId] = useState<string | null>(null);
  const [activeOrder, setActiveOrder] = useState<OrderTrackingData | null>(null);

  const [streaming, setStreaming] = useState(false);
  const [streamingStatus, setStreamingStatus] = useState<string>(DEFAULT_THINKING_MESSAGE);
  const [cartBusy, setCartBusy] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [switchConflict, setSwitchConflict] = useState<RestaurantSwitchConflict | null>(null);
  const [switchBusy, setSwitchBusy] = useState(false);
  const [switchError, setSwitchError] = useState<string | null>(null);
  const [toastMessage, setToastMessage] = useState<string | null>(null);
  const lastCancelledConfirmIdRef = useRef<string | null>(null);

  const hydrateFromMessages = useCallback(
    (
      msgs: ChatMessage[],
      currentCart: CartResponse | null,
      currentProfile: UserProfile | null
    ) => {
      setMessages(msgs);
      const traces: ToolTraceItem[] = [];
      let latestPreview: OrderPreviewResponse | null = null;
      let latestPreviewMsgId: string | null = null;
      let latestReconfirm: ReconfirmData | null = null;
      let latestReconfirmMsgId: string | null = null;
      let latestOrder: OrderTrackingData | null = null;

      for (const m of msgs) {
        if (m.tool_calls && Array.isArray(m.tool_calls)) {
          traces.push(...m.tool_calls);
        }
        const p = m.ui_payload;
        if (!p || typeof p !== "object") continue;
        if (p.type === "order_preview") {
          latestPreview = p.data as OrderPreviewResponse;
          latestPreviewMsgId = m.id;
          latestReconfirm = null;
          latestReconfirmMsgId = null;
        } else if (p.type === "reconfirm_required") {
          latestReconfirm = p.data as ReconfirmData;
          latestReconfirmMsgId = m.id;
        } else if (p.type === "order_placed") {
          latestOrder = placedToTracking(p.data as OrderPlacedData);
          latestPreview = null;
          latestPreviewMsgId = null;
          latestReconfirm = null;
          latestReconfirmMsgId = null;
        } else if (p.type === "order_tracked") {
          latestOrder = p.data as OrderTrackingData;
        } else if (p.type === "order_cancelled") {
          const c = p.data as {
            order_id: string;
            order_number: string;
            status: string;
            cancelled_at: string;
            reason?: string | null;
            refund_amount: number;
            timeline: OrderTrackingData["timeline"];
          };
          if (latestOrder !== null) {
            const prev = latestOrder as OrderTrackingData;
            if (prev.order_id === c.order_id) {
              latestOrder = {
                ...prev,
                status: c.status,
                cancelled_at: c.cancelled_at,
                cancel_reason: c.reason,
                timeline: c.timeline,
              };
            }
          }
        }
      }

      const dismissedIds = loadDismissedPreviewMsgIds();
      const nowMs = Date.now();
      const validPreview = isPreviewActionable(
        latestPreview,
        latestPreviewMsgId,
        currentCart,
        currentProfile,
        dismissedIds,
        nowMs
      );
      const finalPreview = validPreview ? latestPreview : null;
      const finalPreviewMsgId = validPreview ? latestPreviewMsgId : null;
      const validReconfirm = isReconfirmActionable(
        latestReconfirm,
        latestReconfirmMsgId,
        finalPreview,
        currentCart,
        currentProfile,
        dismissedIds,
        nowMs
      );

      setToolTrace(traces);
      setActivePreview(finalPreview);
      setActivePreviewMsgId(finalPreviewMsgId);
      setReconfirm(validReconfirm ? latestReconfirm : null);
      setActiveReconfirmMsgId(validReconfirm ? latestReconfirmMsgId : null);
      setActiveOrder(latestOrder);
    },
    []
  );

  const loadWorkspace = useCallback(async () => {
    const [prof, cartData, sessList] = await Promise.all([
      api.getProfile(),
      api.getCart(),
      api.listChatSessions(),
    ]);
    setProfile(prof);
    setCart(cartData);

    let list = sessList;
    if (list.length === 0) {
      const created = await api.createChatSession("New Order Chat");
      list = [created];
    }
    setSessions(list);
    const chosenId = list[0].id;
    setActiveSessionId(chosenId);
    const detail = await api.getChatSession(chosenId);
    hydrateFromMessages(detail.messages, cartData, prof);
  }, [hydrateFromMessages]);

  useEffect(() => {
    const tok = getStoredToken();
    if (!tok) {
      setInitializing(false);
      return;
    }
    loadWorkspace()
      .catch(() => {
        setStoredToken(null);
        setProfile(null);
      })
      .finally(() => setInitializing(false));
  }, [loadWorkspace]);

  async function handleAuthenticated(user: UserProfile) {
    setProfile(user);
    setInitializing(true);
    try {
      await loadWorkspace();
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Failed to initialize workspace.");
    } finally {
      setInitializing(false);
    }
  }

  async function handleLogout() {
    try {
      await api.logout();
    } catch {
      // ignore
    }
    setStoredToken(null);
    setProfile(null);
    setCart(null);
    setSessions([]);
    setActiveSessionId(null);
    setMessages([]);
    setToolTrace([]);
    setActivePreview(null);
    setActivePreviewMsgId(null);
    setReconfirm(null);
    setActiveReconfirmMsgId(null);
    setActiveOrder(null);
    setShowOrderHistory(false);
    setShowProfile(false);
    setOrderHistoryRefreshKey(0);
    setPaymentContext(null);
    setErrorBanner(null);
    setStreamingStatus(DEFAULT_THINKING_MESSAGE);
    setWorkspaceView("discover");
    setMobilePane("chat");
    lastCancelledConfirmIdRef.current = null;
    clearDismissedPreviewMsgIds();
  }

  async function handleSelectSession(sessionId: string) {
    if (!sessionId || sessionId === activeSessionId) return;
    setErrorBanner(null);
    setActiveSessionId(sessionId);
    setMobilePane("chat");
    const [detail, freshCart, freshProf] = await Promise.all([
      api.getChatSession(sessionId),
      api.getCart(),
      api.getProfile(),
    ]);
    setCart(freshCart);
    setProfile(freshProf);
    hydrateFromMessages(detail.messages, freshCart, freshProf);
  }

  async function handleNewSession() {
    setErrorBanner(null);
    setMobilePane("chat");
    const created = await api.createChatSession("New Order Chat");
    setSessions((prev) => [created, ...prev]);
    setActiveSessionId(created.id);
    setMessages([]);
    setToolTrace([]);
    setActivePreview(null);
    setActivePreviewMsgId(null);
    setReconfirm(null);
    setActiveReconfirmMsgId(null);
    lastCancelledConfirmIdRef.current = null;
  }

  async function sendStreamRequest(payload: { content?: string; ui_action?: UiActionPayload }) {
    if (!activeSessionId || streaming) return;
    setErrorBanner(null);
    setStreamingStatus(DEFAULT_THINKING_MESSAGE);
    setStreaming(true);

    if (payload.content) {
      const tempMsg: ChatMessage = {
        id: `temp_${Date.now()}`,
        role: "user",
        content: payload.content,
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, tempMsg]);
    }

    let sawLivePreview = false;
    let sawLiveReconfirm = false;
    try {
      await streamChatMessage(activeSessionId, payload, (evt) => {
        if (evt.event === "tool_call") {
          const toolName = String(evt.data.name);
          const item: ToolTraceItem = {
            call_id: String(evt.data.call_id),
            name: toolName,
            args: (evt.data.args as Record<string, unknown>) || {},
            running: true,
          };
          setToolTrace((prev) => [...prev, item]);
          setStreamingStatus(TOOL_STATUS_MESSAGES[toolName] ?? DEFAULT_THINKING_MESSAGE);
        } else if (evt.event === "tool_result") {
          const doneItem = evt.data as unknown as ToolTraceItem;
          setToolTrace((prev) =>
            prev.map((it) => (it.call_id === doneItem.call_id ? { ...doneItem, running: false } : it))
          );
          setStreamingStatus(DEFAULT_THINKING_MESSAGE);
        } else if (evt.event === "cart_updated") {
          setCart(evt.data as unknown as CartResponse);
          setActivePreview(null);
          setActivePreviewMsgId(null);
          setReconfirm(null);
          setActiveReconfirmMsgId(null);
        } else if (evt.event === "order_preview") {
          sawLivePreview = true;
          setActivePreview(evt.data as unknown as OrderPreviewResponse);
          setActivePreviewMsgId(null);
          setReconfirm(null);
          setActiveReconfirmMsgId(null);
        } else if (evt.event === "reconfirm_required") {
          sawLiveReconfirm = true;
          setReconfirm(evt.data as unknown as ReconfirmData);
          setActiveReconfirmMsgId(null);
        } else if (evt.event === "order_placed") {
          setActiveOrder(placedToTracking(evt.data as unknown as OrderPlacedData));
          setOrderHistoryRefreshKey((k) => k + 1);
          setActivePreview(null);
          setActivePreviewMsgId(null);
          setReconfirm(null);
          setActiveReconfirmMsgId(null);
        } else if (evt.event === "done") {
          const msgId = typeof evt.data.message_id === "string" ? evt.data.message_id : null;
          if (sawLivePreview && msgId) {
            setActivePreviewMsgId(msgId);
          }
          if (sawLiveReconfirm && msgId) {
            setActiveReconfirmMsgId(msgId);
          }
        } else if (evt.event === "order_tracked") {
          setActiveOrder(evt.data as unknown as OrderTrackingData);
        } else if (evt.event === "restaurant_switch_required") {
          const cf = evt.data as unknown as RestaurantSwitchConflict;
          setSwitchError(null);
          setSwitchConflict(cf);
        } else if (evt.event === "order_cancelled") {
          const c = evt.data as unknown as {
            order_id: string;
            status: string;
            cancelled_at: string;
            reason?: string | null;
            timeline: OrderTrackingData["timeline"];
          };
          setActiveOrder((prev) =>
            prev && prev.order_id === c.order_id
              ? { ...prev, status: c.status, cancelled_at: c.cancelled_at, cancel_reason: c.reason, timeline: c.timeline }
              : prev
          );
          setOrderHistoryRefreshKey((k) => k + 1);
        } else if (evt.event === "assistant_message") {
          const text = String(evt.data.text || "");
          if (text) {
            setMessages((prev) => [
              ...prev,
              {
                id: `asst_${Date.now()}_${Math.random()}`,
                role: "assistant",
                content: text,
                created_at: new Date().toISOString(),
              },
            ]);
          }
        } else if (evt.event === "error") {
          setErrorBanner(`${String(evt.data.code || "ERROR")}: ${String(evt.data.message || "Request failed.")}`);
        }
      });
      const updatedList = await api.listChatSessions();
      setSessions(updatedList);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        handleLogout();
        return;
      }
      setErrorBanner(err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setStreaming(false);
      setStreamingStatus(DEFAULT_THINKING_MESSAGE);
    }
  }

  async function handleCartMutation(fn: () => Promise<CartResponse>) {
    setCartBusy(true);
    setErrorBanner(null);
    try {
      const updated = await fn();
      setCart(updated);
      setActivePreview(null);
      setActivePreviewMsgId(null);
      setReconfirm(null);
      setActiveReconfirmMsgId(null);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Cart update failed.");
    } finally {
      setCartBusy(false);
    }
  }

  async function handleManualPreview() {
    setCartBusy(true);
    setErrorBanner(null);
    try {
      const preview = await api.previewOrder();
      setActivePreview(preview);
      setActivePreviewMsgId(null);
      setReconfirm(null);
      setActiveReconfirmMsgId(null);
      setMobilePane("chat");
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Could not generate order preview.");
    } finally {
      setCartBusy(false);
    }
  }

  function handleCancelReconfirm() {
    const confirmId = activePreview?.confirmation_id ?? reconfirm?.confirmation_id ?? null;
    saveDismissedPreviewMsgId(activePreviewMsgId);
    saveDismissedPreviewMsgId(activeReconfirmMsgId);
    setActivePreview(null);
    setActivePreviewMsgId(null);
    setReconfirm(null);
    setActiveReconfirmMsgId(null);
    setErrorBanner(null);
    if (confirmId && lastCancelledConfirmIdRef.current === confirmId) {
      return;
    }
    if (confirmId) {
      lastCancelledConfirmIdRef.current = confirmId;
    }
    const msgId = `cancel_reconfirm_${confirmId ?? Date.now()}`;
    setMessages((prev) =>
      prev.some((m) => m.id === msgId)
        ? prev
        : [
            ...prev,
            {
              id: msgId,
              role: "assistant",
              content: RECONFIRM_CANCELLED_MESSAGE,
              created_at: new Date().toISOString(),
            },
          ]
    );
  }

  if (initializing) {
    return (
      <main className="loading-screen" role="status" aria-live="polite" aria-label="Loading Twiggy Genie">
        <div className="loading-stage">
          <div className="loading-emblem-wrap" aria-hidden="true">
            <span className="loading-glow" />
            <div className="loading-steam">
              <span />
              <span />
              <span />
            </div>
            <span className="loading-logo">
              <BrandLogoIcon size={34} />
            </span>
          </div>

          <span className="loading-brand">Twiggy Genie</span>
          <h1 className="loading-title">Preparing your Twiggy Genie workspace...</h1>
          <p className="loading-subtitle">
            Getting everything ready for your next delicious discovery.
          </p>

          <div className="loading-progress" aria-hidden="true">
            <span className="loading-progress-bar" />
          </div>
        </div>
      </main>
    );
  }

  if (!profile) {
    return <AuthModal onAuthenticated={handleAuthenticated} />;
  }

  const cartItemCount = cart?.item_count ?? 0;

  return (
    <div className="app-layout">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">
            <BrandLogoIcon size={19} />
          </span>
          <div className="brand-stack">
            <strong className="brand-title">Twiggy Genie</strong>
            <span className="brand-sub">AI Dining Concierge</span>
          </div>
        </div>

        <div className="profile-strip" aria-label="Active profile preferences">
          <span className="strip-item">
            <MapPinIcon size={12} />
            <span>{profile.city}</span>
          </span>
          <span className="strip-divider" aria-hidden="true" />
          <span className={dietPillClass(profile.diet)}>{profile.diet}</span>
          <span className="strip-divider" aria-hidden="true" />
          {profile.allergens.length > 0 ? (
            <span className="pill warn">
              <ShieldCheckIcon size={11} />
              No: {profile.allergens.map((a) => a.replace(/_/g, " ")).join(", ")}
            </span>
          ) : (
            <span className="strip-item muted">
              <ShieldCheckIcon size={12} />
              <span>No allergen blocks</span>
            </span>
          )}
          {profile.default_budget !== null && (
            <>
              <span className="strip-divider" aria-hidden="true" />
              <span className="strip-item">
                <span className="muted">Budget</span>
                <strong>₹{profile.default_budget}</strong>
              </span>
            </>
          )}
        </div>

        <div className="topbar-actions">
          <div className="topbar-view-switch" role="tablist" aria-label="Main view">
            <button
              type="button"
              role="tab"
              aria-selected={workspaceView === "discover"}
              className={`view-switch-btn ${workspaceView === "discover" ? "is-active" : ""}`}
              onClick={() => setWorkspaceView("discover")}
            >
              <CompassIcon size={14} />
              <span>Discover</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={workspaceView === "chat"}
              className={`view-switch-btn ${workspaceView === "chat" ? "is-active" : ""}`}
              onClick={() => {
                setWorkspaceView("chat");
                setMobilePane("chat");
              }}
            >
              <SparkleIcon size={14} />
              <span>Ask Genie</span>
            </button>
          </div>
          <button
            type="button"
            className={`nav-pill-btn ${showOrderHistory ? "is-active" : ""}`}
            aria-pressed={showOrderHistory}
            onClick={() => setShowOrderHistory(true)}
          >
            <HistoryIcon size={14} />
            <span className="nav-btn-label">Order History</span>
          </button>
          <button
            type="button"
            className={`nav-pill-btn ${showProfile ? "is-active" : ""}`}
            aria-pressed={showProfile}
            onClick={() => setShowProfile(true)}
          >
            <UserIcon size={14} />
            <span className="nav-btn-label">Profile</span>
          </button>
          <button type="button" className="nav-pill-btn nav-signout" onClick={handleLogout}>
            <LogOutIcon size={14} />
            <span className="nav-btn-label">Sign Out</span>
          </button>
        </div>
      </header>

      <nav className="mobile-nav" aria-label="Workspace view">
        <button
          type="button"
          className={workspaceView === "discover" ? "active" : ""}
          onClick={() => setWorkspaceView("discover")}
        >
          <CompassIcon size={14} />
          Discover
        </button>
        <button
          type="button"
          className={workspaceView === "chat" && mobilePane === "chat" ? "active" : ""}
          onClick={() => {
            setWorkspaceView("chat");
            setMobilePane("chat");
          }}
        >
          <SparkleIcon size={14} />
          Genie
        </button>
        <button
          type="button"
          className={workspaceView === "chat" && mobilePane === "side" ? "active" : ""}
          onClick={() => {
            setWorkspaceView("chat");
            setMobilePane("side");
          }}
        >
          <CartIcon size={14} />
          Cart
          {cartItemCount > 0 && <span className="count-badge">{cartItemCount}</span>}
        </button>
        <button
          type="button"
          className={showOrderHistory ? "active" : ""}
          onClick={() => setShowOrderHistory(true)}
        >
          <HistoryIcon size={14} />
          History
        </button>
      </nav>

      {workspaceView === "discover" ? (
        <main className="discovery-shell">
          <DiscoveryView
            profile={profile}
            onOpenChat={(prompt) => {
              setWorkspaceView("chat");
              setMobilePane("chat");
              if (prompt) {
                void sendStreamRequest({ content: prompt });
              }
            }}
          />
        </main>
      ) : (
      <main className="workspace">
        <aside className="history-sidebar" aria-label="Chat history">
          <button
            type="button"
            className="new-chat-cta"
            disabled={streaming}
            onClick={handleNewSession}
          >
            <PlusIcon size={15} />
            <span>New Conversation</span>
          </button>

          <div className="history-head">
            <span className="history-title">Conversations</span>
            <span className="history-count">{sessions.length}</span>
          </div>

          <div className="history-list">
            {sessions.map((s) => (
              <button
                key={s.id}
                type="button"
                className={`session-item ${s.id === activeSessionId ? "active" : ""}`}
                onClick={() => void handleSelectSession(s.id)}
              >
                <span className="session-icon-wrap" aria-hidden="true">
                  <ChatIcon size={13} />
                </span>
                <span className="session-item-text">
                  <span className="session-item-title">{s.title}</span>
                  <span className="session-item-meta">{formatShortDate(s.updated_at)}</span>
                </span>
              </button>
            ))}
          </div>

          <div className="sidebar-footer-card">
            <div className="sidebar-footer-head">
              <ShieldCheckIcon size={14} />
              <span>Safety Guardrails</span>
            </div>
            <p className="sidebar-footer-copy">
              Diet (<strong>{profile.diet}</strong>) and allergen rules are strictly enforced server-side on every order.
            </p>
            <button
              type="button"
              className="sidebar-footer-link"
              onClick={() => setShowProfile(true)}
            >
              Manage Preferences
            </button>
          </div>
        </aside>

        <ChatPanel
          className={mobilePane === "side" ? "pane-hidden-mobile" : ""}
          sessions={sessions}
          activeSessionId={activeSessionId}
          messages={messages}
          cart={cart}
          activeOrder={activeOrder}
          profile={profile}
          activePreview={activePreview}
          reconfirm={reconfirm}
          streaming={streaming}
          streamingStatus={streamingStatus}
          errorBanner={errorBanner}
          onSelectSession={handleSelectSession}
          onNewSession={handleNewSession}
          onSendMessage={(text) => void sendStreamRequest({ content: text })}
          onConfirmOrder={(hv) => {
            if (!activePreview) return;
            setErrorBanner(null);
            setPaymentContext({
              preview: activePreview,
              highValueConfirmed: hv,
            });
          }}
          onDismissPreview={() => {
            saveDismissedPreviewMsgId(activePreviewMsgId);
            saveDismissedPreviewMsgId(activeReconfirmMsgId);
            setActivePreview(null);
            setActivePreviewMsgId(null);
            setReconfirm(null);
            setActiveReconfirmMsgId(null);
            setErrorBanner(null);
          }}
          onCancelReconfirm={handleCancelReconfirm}
        />

        <aside className={`sidebar ${mobilePane === "chat" ? "pane-hidden-mobile" : ""}`}>
          <CartPanel
            cart={cart}
            busy={cartBusy || streaming}
            onUpdateQty={(dishId, qty) =>
              void handleCartMutation(() => api.updateCartItem(dishId, qty))
            }
            onRemoveItem={(dishId) =>
              void handleCartMutation(() => api.removeCartItem(dishId))
            }
            onClear={() => void handleCartMutation(() => api.clearCart())}
            onPreview={() => void handleManualPreview()}
          />

          {activeOrder && (
            <OrderTracker
              order={activeOrder}
              busy={streaming}
              onRefresh={(orderId) =>
                void sendStreamRequest({
                  ui_action: { type: "track_order", order_id: orderId },
                })
              }
              onCancel={(orderId) =>
                void sendStreamRequest({
                  ui_action: {
                    type: "cancel_order",
                    order_id: orderId,
                    reason: "Cancelled by user from web app",
                  },
                })
              }
            />
          )}

          <ToolActivityFeed items={toolTrace} />
        </aside>
      </main>
      )}

      {paymentContext && (
        <DemoPaymentModal
          preview={paymentContext.preview}
          highValueConfirmed={paymentContext.highValueConfirmed}
          onOrderConfirmed={(result) => {
            if (!result.order) return;
            setActiveOrder(placedToTracking(result.order));
            setActivePreview(null);
            setActivePreviewMsgId(null);
            setReconfirm(null);
            setActiveReconfirmMsgId(null);
            setOrderHistoryRefreshKey((k) => k + 1);
            const isCodOrder = result.payment.method === "cod";
            setMessages((prev) => [
              ...prev,
              {
                id: `order_confirmed_${result.order!.id}`,
                role: "assistant",
                content: isCodOrder
                  ? `**Order Confirmed!** Your Cash on Delivery order **${result.order!.order_number}** from **${result.order!.restaurant_name}** (₹${result.order!.total_amount}) has been placed. **Payment Pending** — please pay cash when your order is delivered. Estimated delivery: **${result.order!.eta_minutes} min**.`
                  : `**Order Confirmed!** Your order **${result.order!.order_number}** from **${result.order!.restaurant_name}** (₹${result.order!.total_amount}) has been placed after successful demo payment (**${result.payment.transaction_ref}**). Estimated delivery: **${result.order!.eta_minutes} min**.`,
                created_at: new Date().toISOString(),
              },
            ]);
            void api.getCart().then(setCart).catch(() => undefined);
          }}
          onOpenOrderHistory={() => {
            setPaymentContext(null);
            setShowOrderHistory(true);
          }}
          onClose={() => setPaymentContext(null)}
        />
      )}

      {showOrderHistory && (
        <OrderHistoryDrawer
          refreshKey={orderHistoryRefreshKey}
          onClose={() => setShowOrderHistory(false)}
        />
      )}

      {showProfile && (
        <ProfileDrawer
          profile={profile}
          onUpdated={async (updated) => {
            setProfile(updated);
            setActivePreview(null);
            setActivePreviewMsgId(null);
            setReconfirm(null);
            setActiveReconfirmMsgId(null);
            const freshCart = await api.getCart();
            setCart(freshCart);
          }}
          onClose={() => setShowProfile(false)}
        />
      )}

      {switchConflict && (
        <SwitchRestaurantModal
          conflict={switchConflict}
          busy={switchBusy}
          error={switchError}
          onKeepCart={() => {
            setSwitchConflict(null);
            setSwitchError(null);
          }}
          onConfirmSwitch={async () => {
            if (switchBusy) return;
            setSwitchBusy(true);
            setSwitchError(null);
            try {
              const updated = await api.addCartItem(
                switchConflict.dish_id,
                switchConflict.quantity || 1,
                true
              );
              setCart(updated);
              setActivePreview(null);
              setActivePreviewMsgId(null);
              setReconfirm(null);
              setActiveReconfirmMsgId(null);
              const dishLabel = switchConflict.dish_name || switchConflict.dish_id;
              const nextName = switchConflict.requested_restaurant_name;
              setSwitchConflict(null);
              setToastMessage(`Switched cart to ${nextName} and added ${dishLabel}.`);
              window.setTimeout(() => setToastMessage(null), 4000);
            } catch (err) {
              setSwitchError(
                err instanceof Error
                  ? err.message
                  : "Could not switch restaurants. Your current cart is unchanged."
              );
            } finally {
              setSwitchBusy(false);
            }
          }}
        />
      )}

      {toastMessage && (
        <div className="app-toast" role="status" aria-live="polite">
          {toastMessage}
        </div>
      )}
    </div>
  );
}
