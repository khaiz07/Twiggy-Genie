import { useCallback, useEffect, useState } from "react";
import { ApiError, api, getStoredToken, setStoredToken, streamChatMessage } from "./api/client";
import AuthModal from "./components/AuthModal";
import CartPanel from "./components/CartPanel";
import ChatPanel from "./components/ChatPanel";
import OrderTracker from "./components/OrderTracker";
import ProfileDrawer from "./components/ProfileDrawer";
import ToolActivityFeed from "./components/ToolActivityFeed";
import type {
  CartResponse,
  ChatMessage,
  ChatSession,
  OrderPlacedData,
  OrderPreviewResponse,
  OrderTrackingData,
  ReconfirmData,
  ToolTraceItem,
  UiActionPayload,
  UserProfile,
} from "./types";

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

export default function App() {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [initializing, setInitializing] = useState(true);
  const [showProfile, setShowProfile] = useState(false);

  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [toolTrace, setToolTrace] = useState<ToolTraceItem[]>([]);

  const [cart, setCart] = useState<CartResponse | null>(null);
  const [activePreview, setActivePreview] = useState<OrderPreviewResponse | null>(null);
  const [reconfirm, setReconfirm] = useState<ReconfirmData | null>(null);
  const [activeOrder, setActiveOrder] = useState<OrderTrackingData | null>(null);

  const [streaming, setStreaming] = useState(false);
  const [cartBusy, setCartBusy] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const hydrateFromMessages = useCallback((msgs: ChatMessage[]) => {
    setMessages(msgs);
    const traces: ToolTraceItem[] = [];
    let latestPreview: OrderPreviewResponse | null = null;
    let latestReconfirm: ReconfirmData | null = null;
    let latestOrder: OrderTrackingData | null = null;

    for (const m of msgs) {
      if (m.tool_calls && Array.isArray(m.tool_calls)) {
        traces.push(...m.tool_calls);
      }
      const p = m.ui_payload;
      if (!p || typeof p !== "object") continue;
      if (p.type === "order_preview") {
        latestPreview = p.data as OrderPreviewResponse;
        latestReconfirm = null;
      } else if (p.type === "reconfirm_required") {
        latestReconfirm = p.data as ReconfirmData;
      } else if (p.type === "order_placed") {
        latestOrder = placedToTracking(p.data as OrderPlacedData);
        latestPreview = null;
        latestReconfirm = null;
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
    setToolTrace(traces);
    setActivePreview(latestPreview);
    setReconfirm(latestReconfirm);
    setActiveOrder(latestOrder);
  }, []);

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
    hydrateFromMessages(detail.messages);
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
    setReconfirm(null);
    setActiveOrder(null);
    setErrorBanner(null);
  }

  async function handleSelectSession(sessionId: string) {
    if (!sessionId || sessionId === activeSessionId) return;
    setErrorBanner(null);
    setActiveSessionId(sessionId);
    const detail = await api.getChatSession(sessionId);
    hydrateFromMessages(detail.messages);
  }

  async function handleNewSession() {
    setErrorBanner(null);
    const created = await api.createChatSession("New Order Chat");
    setSessions((prev) => [created, ...prev]);
    setActiveSessionId(created.id);
    setMessages([]);
    setToolTrace([]);
    setActivePreview(null);
    setReconfirm(null);
  }

  async function sendStreamRequest(payload: { content?: string; ui_action?: UiActionPayload }) {
    if (!activeSessionId || streaming) return;
    setErrorBanner(null);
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

    try {
      await streamChatMessage(activeSessionId, payload, (evt) => {
        if (evt.event === "tool_call") {
          const item: ToolTraceItem = {
            call_id: String(evt.data.call_id),
            name: String(evt.data.name),
            args: (evt.data.args as Record<string, unknown>) || {},
            running: true,
          };
          setToolTrace((prev) => [...prev, item]);
        } else if (evt.event === "tool_result") {
          const doneItem = evt.data as unknown as ToolTraceItem;
          setToolTrace((prev) =>
            prev.map((it) => (it.call_id === doneItem.call_id ? { ...doneItem, running: false } : it))
          );
        } else if (evt.event === "cart_updated") {
          setCart(evt.data as unknown as CartResponse);
          setActivePreview(null);
          setReconfirm(null);
        } else if (evt.event === "order_preview") {
          setActivePreview(evt.data as unknown as OrderPreviewResponse);
          setReconfirm(null);
        } else if (evt.event === "reconfirm_required") {
          setReconfirm(evt.data as unknown as ReconfirmData);
        } else if (evt.event === "order_placed") {
          setActiveOrder(placedToTracking(evt.data as unknown as OrderPlacedData));
          setActivePreview(null);
          setReconfirm(null);
        } else if (evt.event === "order_tracked") {
          setActiveOrder(evt.data as unknown as OrderTrackingData);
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
      // Refresh session list so auto-generated titles appear promptly.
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
    }
  }

  async function handleCartMutation(fn: () => Promise<CartResponse>) {
    setCartBusy(true);
    setErrorBanner(null);
    try {
      const updated = await fn();
      setCart(updated);
      setActivePreview(null);
      setReconfirm(null);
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
      setReconfirm(null);
    } catch (err) {
      setErrorBanner(err instanceof Error ? err.message : "Could not generate order preview.");
    } finally {
      setCartBusy(false);
    }
  }

  if (initializing) {
    return <main className="loading-screen">Loading Twiggy Genie...</main>;
  }

  if (!profile) {
    return <AuthModal onAuthenticated={handleAuthenticated} />;
  }

  return (
    <div className="app-layout">
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          <strong>Twiggy Genie</strong>
          <span className="pill subtle">{profile.city}</span>
          <span className="pill subtle">{profile.diet}</span>
          {profile.allergens.length > 0 && (
            <span className="pill warn">No: {profile.allergens.join(", ")}</span>
          )}
        </div>
        <div className="row-actions">
          <button type="button" className="btn-ghost small" onClick={() => setShowProfile(true)}>
            Profile
          </button>
          <button type="button" className="btn-ghost small" onClick={handleLogout}>
            Sign Out
          </button>
        </div>
      </header>

      <main className="workspace">
        <ChatPanel
          sessions={sessions}
          activeSessionId={activeSessionId}
          messages={messages}
          activePreview={activePreview}
          reconfirm={reconfirm}
          streaming={streaming}
          errorBanner={errorBanner}
          onSelectSession={handleSelectSession}
          onNewSession={handleNewSession}
          onSendMessage={(text) => void sendStreamRequest({ content: text })}
          onConfirmOrder={(hv) => {
            if (!activePreview) return;
            void sendStreamRequest({
              ui_action: {
                type: "confirm_order",
                confirmation_id: activePreview.confirmation_id,
                high_value_confirmed: hv,
              },
            });
          }}
          onDismissPreview={() => {
            setActivePreview(null);
            setReconfirm(null);
          }}
        />

        <aside className="sidebar">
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

      {showProfile && (
        <ProfileDrawer
          profile={profile}
          onUpdated={async (updated) => {
            setProfile(updated);
            setActivePreview(null);
            setReconfirm(null);
            const freshCart = await api.getCart();
            setCart(freshCart);
          }}
          onClose={() => setShowProfile(false)}
        />
      )}
    </div>
  );
}
