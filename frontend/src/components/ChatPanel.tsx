import { useEffect, useRef, useState, type FormEvent } from "react";
import type { ChatMessage, ChatSession, OrderPreviewResponse, ReconfirmData } from "../types";
import {
  AlertTriangleIcon,
  PlusIcon,
  SendIcon,
  ShieldCheckIcon,
  SparkleIcon,
  UserIcon,
} from "./Icons";
import MessageContent from "./MessageContent";
import OrderPreviewCard from "./OrderPreviewCard";

interface Props {
  sessions: ChatSession[];
  activeSessionId: string | null;
  messages: ChatMessage[];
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
  "Find me vegetarian food under ₹500",
  "Show me the menu for R001",
  "Preview my order",
  "What's the status of my order?",
];

export default function ChatPanel({
  sessions,
  activeSessionId,
  messages,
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
          </span>
          <div style={{ minWidth: 0 }}>
            <div className="chat-topbar-title">{activeSession?.title || "Twiggy Genie"}</div>
            <div className="chat-topbar-sub">Verified MCP tools · Server-side guardrails active</div>
          </div>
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
            <span className="empty-chat-badge">
              <SparkleIcon size={24} />
            </span>
            <h2>What are you craving today?</h2>
            <p>
              Ask naturally for cuisines, budgets, or dishes. Twiggy Genie verifies availability via MCP, enforces your dietary and allergen rules on the backend, and never places an order without your explicit confirmation.
            </p>
            <div className="chip-grid center">
              {QUICK_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="chip prompt-chip"
                  disabled={streaming}
                  onClick={() => onSendMessage(prompt)}
                >
                  {prompt}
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
