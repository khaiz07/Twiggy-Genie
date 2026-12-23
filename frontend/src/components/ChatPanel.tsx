import { useState, type FormEvent } from "react";
import type { ChatMessage, ChatSession, OrderPreviewResponse, ReconfirmData } from "../types";
import OrderPreviewCard from "./OrderPreviewCard";

interface Props {
  sessions: ChatSession[];
  activeSessionId: string | null;
  messages: ChatMessage[];
  activePreview: OrderPreviewResponse | null;
  reconfirm: ReconfirmData | null;
  streaming: boolean;
  errorBanner: string | null;
  onSelectSession: (id: string) => void;
  onNewSession: () => void;
  onSendMessage: (text: string) => void;
  onConfirmOrder: (highValueConfirmed: boolean) => void;
  onDismissPreview: () => void;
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
  errorBanner,
  onSelectSession,
  onNewSession,
  onSendMessage,
  onConfirmOrder,
  onDismissPreview,
}: Props) {
  const [input, setInput] = useState("");

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const clean = input.trim();
    if (!clean || streaming) return;
    setInput("");
    onSendMessage(clean);
  }

  return (
    <section className="chat-panel">
      <div className="chat-topbar">
        <div className="session-switcher">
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
            + New Chat
          </button>
        </div>
      </div>

      <div className="chat-messages">
        {messages.length === 0 && (
          <div className="empty-chat">
            <h2>What would you like to eat today?</h2>
            <p className="muted">
              Ask in natural language. Twiggy Genie discovers real restaurants via MCP, enforces your diet and allergen rules on the backend, and never places an order without your explicit confirmation.
            </p>
            <div className="chip-grid center">
              {QUICK_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="chip"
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
            <div className="msg-role">{msg.role === "user" ? "You" : "Twiggy Genie"}</div>
            <div className="msg-content">{msg.content}</div>
            {msg.tool_calls && msg.tool_calls.length > 0 && (
              <div className="msg-tools muted small">
                Tools: {msg.tool_calls.map((t) => `${t.name} (${t.ok ? "ok" : "blocked"})`).join(" → ")}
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
          />
        )}

        {streaming && (
          <div className="streaming-indicator">Working with MCP tools...</div>
        )}

        {errorBanner && <div className="alert error">{errorBanner}</div>}
      </div>

      <form className="chat-composer" onSubmit={handleSubmit}>
        <input
          type="text"
          value={input}
          disabled={streaming}
          placeholder="Ask for restaurants, dishes, add portions, preview or track orders..."
          onChange={(e) => setInput(e.target.value)}
        />
        <button type="submit" className="btn-primary" disabled={streaming || !input.trim()}>
          Send
        </button>
      </form>
    </section>
  );
}
