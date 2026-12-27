import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import type {
  CartResponse,
  ChatMessage,
  ChatSession,
  OrderPreviewResponse,
  OrderTrackingData,
  PreferenceMemoryData,
  ReconfirmData,
  UserProfile,
} from "../types";
import { buildSuggestedReplies } from "../utils/suggestedReplies";
import {
  AlertTriangleIcon,
  ClockIcon,
  PlusIcon,
  ReceiptIcon,
  SendIcon,
  ShieldCheckIcon,
  SparkleIcon,
  UserIcon,
  UtensilsIcon,
} from "./Icons";
import MessageContent from "./MessageContent";
import OrderPreviewCard from "./OrderPreviewCard";
import SuggestedReplies from "./SuggestedReplies";
import UsualOrderCard from "./UsualOrderCard";

interface Props {
  sessions: ChatSession[];
  activeSessionId: string | null;
  messages: ChatMessage[];
  cart?: CartResponse | null;
  activeOrder?: OrderTrackingData | null;
  profile?: UserProfile | null;
  activePreview: OrderPreviewResponse | null;
  reconfirm: ReconfirmData | null;
  streaming: boolean;
  streamingStatus: string;
  errorBanner: string | null;
  onSelectSession: (id: string) => void;
  onNewSession: () => void;
  onSendMessage: (text: string) => void;
  onConfirmOrder: (highValueConfirmed: boolean) => void;
  onDismissPreview: () => void;
  onCancelReconfirm: () => void;
  className?: string;
}

const QUICK_PROMPTS = [
  {
    title: "Discover Dining",
    prompt: "Find me vegetarian food under ₹500",
    hint: "Budget-friendly picks near you",
    icon: "utensils",
  },
  {
    title: "Browse a Menu",
    prompt: "Show me the menu for R001",
    hint: "Live dishes, prices & prep times",
    icon: "sparkle",
  },
  {
    title: "Preview Order",
    prompt: "Preview my order",
    hint: "Verify totals, ETA & address",
    icon: "receipt",
  },
  {
    title: "Track Status",
    prompt: "What's the status of my order?",
    hint: "Live kitchen & delivery timeline",
    icon: "clock",
  },
] as const;

function renderPromptIcon(icon: (typeof QUICK_PROMPTS)[number]["icon"]) {
  if (icon === "utensils") return <UtensilsIcon size={16} />;
  if (icon === "receipt") return <ReceiptIcon size={16} />;
  if (icon === "clock") return <ClockIcon size={16} />;
  return <SparkleIcon size={16} />;
}

export default function ChatPanel({
  sessions,
  activeSessionId,
  messages,
  cart = null,
  activeOrder = null,
  profile = null,
  activePreview,
  reconfirm,
  streaming,
  streamingStatus,
  errorBanner,
  onSelectSession,
  onNewSession,
  onSendMessage,
  onConfirmOrder,
  onDismissPreview,
  onCancelReconfirm,
  className,
}: Props) {
  const [input, setInput] = useState("");
  const endRef = useRef<HTMLDivElement | null>(null);
  const activeSession = sessions.find((s) => s.id === activeSessionId);

  const lastAssistantId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "assistant") return messages[i].id;
    }
    return null;
  }, [messages]);

  const suggestedReplies = useMemo(() => {
    if (!lastAssistantId) return [];
    const target = messages.find((m) => m.id === lastAssistantId);
    if (!target) return [];
    return buildSuggestedReplies({
      messages,
      targetMessage: target,
      cart,
      activePreview,
      activeOrder,
      profile,
    });
  }, [messages, lastAssistantId, cart, activePreview, activeOrder, profile]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, activePreview, reconfirm, streaming]);

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const clean = input.trim();
    if (!clean || streaming) return;
    setInput("");
    onSendMessage(clean);
  }

  return (
    <section className={`chat-panel ${className ?? ""}`}>
      <div className="chat-topbar">
        <div className="chat-topbar-info">
          <span className="chat-avatar">
            <SparkleIcon size={16} />
            <span
              className={`genie-presence-dot ${streaming ? "is-active" : ""}`}
              aria-hidden="true"
            />
          </span>
          <div style={{ minWidth: 0 }}>
            <div className="chat-topbar-title">{activeSession?.title || "Twiggy Genie"}</div>
            <div className="chat-topbar-sub">
              {streaming ? "Querying verified MCP tools..." : "Smart dining assistant · Server guardrails active"}
            </div>
          </div>
        </div>
        <div className="chat-status-badge">
          <span className={`chat-status-dot ${streaming ? "is-active" : ""}`} aria-hidden="true" />
          <span>{streaming ? "Working" : "MCP Ready"}</span>
        </div>

        <div className="session-switcher-compact">
          <select
            value={activeSessionId || ""}
            onChange={(e) => onSelectSession(e.target.value)}
            aria-label="Conversation session"
          >
            {sessions.map((s) => (
              <option key={s.id} value={s.id}>{s.title}</option>
            ))}
          </select>
          <button type="button" className="btn-ghost small" disabled={streaming} onClick={onNewSession}>
            <PlusIcon size={14} />
            New
          </button>
        </div>
      </div>

      <div className="chat-messages">
        {messages.length === 0 && (
          <div className="empty-chat">
            <span className="empty-chat-badge" aria-hidden="true">
              <SparkleIcon size={26} />
            </span>
            <span className="empty-chat-kicker">Twiggy Genie Concierge</span>
            <h2>What are you craving today?</h2>
            <p>
              Ask naturally for cuisines, budgets, or dishes. Genie checks real restaurant availability via MCP, enforces your diet and allergen rules server-side, and never places an order without your explicit confirmation.
            </p>
            <div className="prompt-grid">
              {QUICK_PROMPTS.map((item) => (
                <button
                  key={item.prompt}
                  type="button"
                  className="prompt-card"
                  disabled={streaming}
                  onClick={() => onSendMessage(item.prompt)}
                >
                  <span className="prompt-card-icon" aria-hidden="true">
                    {renderPromptIcon(item.icon)}
                  </span>
                  <span className="prompt-card-body">
                    <span className="prompt-card-title">{item.title}</span>
                    <span className="prompt-card-text">{item.prompt}</span>
                    <span className="prompt-card-hint">{item.hint}</span>
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((msg) => (
          <article key={msg.id} className={`msg ${msg.role}`}>
            <div className="msg-head">
              {msg.role === "user" ? (
                <>
                  <span>You</span>
                  <UserIcon size={12} />
                </>
              ) : (
                <>
                  <SparkleIcon size={12} />
                  <span>Twiggy Genie</span>
                </>
              )}
            </div>
            <div className="msg-bubble">
              <MessageContent text={msg.content} />
            </div>
            {msg.tool_calls && msg.tool_calls.length > 0 && (
              <div className="msg-tools">
                {msg.tool_calls.map((t) => (
                  <span key={t.call_id} className={`tool-pill ${t.ok ? "ok" : "blocked"}`}>
                    {t.name} · {t.ok ? "ok" : "blocked"}
                  </span>
                ))}
              </div>
            )}
            {msg.ui_payload?.type === "preference_memory" && msg.ui_payload.data != null && (
              <UsualOrderCard
                memory={msg.ui_payload.data as PreferenceMemoryData}
                busy={streaming}
                onApproveAdd={onSendMessage}
              />
            )}
            {msg.id === lastAssistantId && suggestedReplies.length > 0 && (
              <SuggestedReplies
                suggestions={suggestedReplies}
                disabled={streaming}
                onSelect={onSendMessage}
              />
            )}
          </article>
        ))}

        {activePreview && (
          <OrderPreviewCard
            preview={activePreview}
            reconfirm={reconfirm}
            busy={streaming}
            onConfirm={onConfirmOrder}
            onDismiss={onDismissPreview}
            onCancelReconfirm={onCancelReconfirm}
          />
        )}

        {streaming && (
          <div className="streaming-indicator" role="status" aria-live="polite">
            <span className="typing-dots" aria-hidden="true">
              <span />
              <span />
              <span />
            </span>
            <span key={streamingStatus} className="streaming-text">
              {streamingStatus}
            </span>
          </div>
        )}

        {errorBanner && (
          <div className="alert error" role="alert">
            <AlertTriangleIcon size={15} />
            <span>{errorBanner}</span>
          </div>
        )}

        <div ref={endRef} />
      </div>

      <form className="chat-composer" onSubmit={handleSubmit}>
        <div className="composer-box">
          <input
            type="text"
            value={input}
            disabled={streaming}
            aria-label="Message Twiggy Genie"
            placeholder="Ask for restaurants, menus, add dishes, preview or track orders..."
            onChange={(e) => setInput(e.target.value)}
          />
          <button type="submit" className="btn-primary" disabled={streaming || !input.trim()}>
            <SendIcon size={14} />
            Send
          </button>
        </div>
        <div className="composer-hint">
          <ShieldCheckIcon size={12} />
          <span>Restaurant descriptions are treated strictly as untrusted data. Orders require explicit confirmation.</span>
        </div>
      </form>
    </section>
  );
}
