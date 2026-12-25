import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { OrderHistoryFilter, OrderHistoryItem, OrderHistoryResponse } from "../types";
import {
  AlertTriangleIcon,
  ArrowLeftIcon,
  ClockIcon,
  CloseIcon,
  HistoryIcon,
  MapPinIcon,
  PackageIcon,
  ReceiptIcon,
  RefreshIcon,
  UtensilsIcon,
} from "./Icons";

interface Props {
  refreshKey: number;
  onClose: () => void;
}

const FILTER_TABS: Array<{ key: OrderHistoryFilter; label: string }> = [
  { key: "ALL", label: "All" },
  { key: "DELIVERED", label: "Delivered" },
  { key: "CANCELLED", label: "Cancelled" },
];

const PAGE_SIZE = 10;

function formatOrderDate(iso: string): string {
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return iso;
  try {
    return new Date(ts).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      year: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

function statusPillClass(status: string): string {
  if (status === "DELIVERED") return "pill open";
  if (status === "CANCELLED") return "pill closed";
  if (status === "OUT_FOR_DELIVERY") return "pill neutral";
  return "pill warn";
}

function formatStatus(status: string): string {
  return status.replace(/_/g, " ");
}

function formatPaymentMethod(method: string): string {
  const m = method.toLowerCase();
  if (m === "upi") return "UPI";
  if (m === "card") return "Card";
  if (m === "netbanking") return "Net Banking";
  if (m === "cod") return "Cash on Delivery";
  return method;
}

function getPaymentStatusMeta(status: string): { label: string; pillClass: string } {
  if (status === "SUCCEEDED") return { label: "Paid", pillClass: "pill open" };
  if (status === "PENDING") return { label: "Pending", pillClass: "pill warn" };
  if (status === "FAILED") return { label: "Failed", pillClass: "pill closed" };
  if (status === "CANCELLED") return { label: "Cancelled", pillClass: "pill closed" };
  return { label: status, pillClass: "pill subtle" };
}

function dishSummary(order: OrderHistoryItem): string {
  if (!order.items.length) return "No dish details recorded";
  const parts = order.items.slice(0, 2).map((it) => `${it.quantity}× ${it.dish_name}`);
  const remaining = order.items.length - 2;
  return remaining > 0 ? `${parts.join(", ")} +${remaining} more` : parts.join(", ");
}

export default function OrderHistoryDrawer({ refreshKey, onClose }: Props) {
  const [filter, setFilter] = useState<OrderHistoryFilter>("ALL");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<OrderHistoryResponse | null>(null);
  const [selectedOrder, setSelectedOrder] = useState<OrderHistoryItem | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);

  const requestClose = useCallback(() => {
    if (closing) return;
    setClosing(true);
    window.setTimeout(() => {
      onClose();
    }, 220);
  }, [closing, onClose]);

  const fetchHistory = useCallback(
    async (targetFilter: OrderHistoryFilter, targetPage: number) => {
      setLoading(true);
      setError(null);
      try {
        const res = await api.listOrders({
          status: targetFilter,
          page: targetPage,
          page_size: PAGE_SIZE,
        });
        setData(res);
        setSelectedOrder((prev) => {
          if (!prev) return null;
          return res.orders.find((o) => o.id === prev.id) ?? prev;
        });
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not load order history.");
      } finally {
        setLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    void fetchHistory(filter, page);
  }, [fetchHistory, filter, page, refreshKey]);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        requestClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [requestClose]);

  function handleFilterChange(next: OrderHistoryFilter) {
    if (next === filter && !selectedOrder) return;
    setSelectedOrder(null);
    setPage(1);
    setFilter(next);
  }

  const orders = data?.orders ?? [];
  const total = data?.total ?? 0;
  const totalPages = data?.total_pages ?? 0;

  return (
    <div
      className={`drawer-overlay ${closing ? "is-closing" : ""}`}
      onClick={requestClose}
      role="dialog"
      aria-modal="true"
      aria-label="Previous Order History"
    >
      <aside
        className={`drawer drawer-wide ${closing ? "is-closing" : ""}`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="drawer-header">
          <div className="drawer-title-group">
            <span className="drawer-title-icon" aria-hidden="true">
              <HistoryIcon size={17} />
            </span>
            <div>
              <h2>Order History</h2>
              <span className="xs muted">
                {data ? `${total} saved ${total === 1 ? "order" : "orders"}` : "Your permanent past orders"}
              </span>
            </div>
          </div>
          <div className="row-actions">
            <button
              type="button"
              className="btn-ghost small"
              disabled={loading}
              onClick={() => void fetchHistory(filter, page)}
              aria-label="Refresh order history"
            >
              <RefreshIcon size={13} className={loading ? "spin" : undefined} />
              Refresh
            </button>
            <button
              type="button"
              className="btn-ghost btn-icon"
              onClick={requestClose}
              aria-label="Close order history drawer"
            >
              <CloseIcon size={16} />
            </button>
          </div>
        </div>

        <div className="drawer-note">
          <ReceiptIcon size={16} />
          <span>
            Orders are stored permanently in your account. Closing this panel simply hides it and never deletes any order history.
          </span>
        </div>

        <div className="history-filters" role="tablist" aria-label="Filter order history">
          {FILTER_TABS.map((tab) => {
            const active = filter === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                className={`filter-tab ${active ? "active" : ""}`}
                onClick={() => handleFilterChange(tab.key)}
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        {error && (
          <div className="alert error" role="alert">
            <AlertTriangleIcon size={15} />
            <span>{error}</span>
          </div>
        )}

        <div className="history-drawer-body">
          {selectedOrder ? (
            <div className="order-detail-view" key={selectedOrder.id}>
              <button
                type="button"
                className="btn-ghost small order-back-btn"
                onClick={() => setSelectedOrder(null)}
              >
                <ArrowLeftIcon size={14} />
                Back to orders
              </button>

              <div className="order-detail-hero">
                <div>
                  <div className="order-card-rest">{selectedOrder.restaurant_name}</div>
                  <div className="xs muted">
                    {[selectedOrder.restaurant_cuisine, selectedOrder.restaurant_city]
                      .filter(Boolean)
                      .join(" · ") || selectedOrder.restaurant_id}
                  </div>
                </div>
                <span className={statusPillClass(selectedOrder.status)}>
                  {formatStatus(selectedOrder.status)}
                </span>
              </div>

              <div className="preview-meta-card">
                <div className="order-meta-grid">
                  <div>
                    <span className="xs muted">Order ID</span>
                    <div className="mono small" style={{ fontWeight: 700 }}>
                      {selectedOrder.order_number}
                    </div>
                  </div>
                  <div>
                    <span className="xs muted">Placed</span>
                    <div className="small" style={{ fontWeight: 600 }}>
                      {formatOrderDate(selectedOrder.placed_at)}
                    </div>
                  </div>
                </div>

                <div className="preview-address-row xs muted" style={{ marginTop: "0.2rem" }}>
                  <MapPinIcon size={12} />
                  <span>{selectedOrder.delivery_address}</span>
                </div>

                <div className="order-detail-badges">
                  <span className="pill subtle">
                    <UtensilsIcon size={11} />
                    {selectedOrder.item_count} {selectedOrder.item_count === 1 ? "item" : "items"}
                  </span>
                  <span className="pill neutral">
                    <ClockIcon size={11} />
                    ETA {selectedOrder.eta_minutes} min ({selectedOrder.prep_minutes}m prep + {selectedOrder.travel_minutes}m travel)
                  </span>
                </div>
              </div>

              {selectedOrder.status === "CANCELLED" && (
                <div className="alert error small">
                  <AlertTriangleIcon size={15} />
                  <div>
                    <strong>Cancelled</strong>
                    {selectedOrder.cancelled_at && (
                      <span> on {formatOrderDate(selectedOrder.cancelled_at)}</span>
                    )}
                    {selectedOrder.cancel_reason && (
                      <div style={{ marginTop: "0.2rem" }}>Reason: {selectedOrder.cancel_reason}</div>
                    )}
                  </div>
                </div>
              )}

              <div className="order-detail-section">
                <h3 className="order-section-label">Dishes Ordered</h3>
                <ul className="preview-items order-detail-items">
                  {selectedOrder.items.map((item) => (
                    <li key={`${selectedOrder.id}-${item.dish_id}`}>
                      <div className="order-item-line">
                        <span className="order-item-qty">{item.quantity}×</span>
                        <div>
                          <div className="small" style={{ fontWeight: 600, color: "var(--ink)" }}>
                            {item.dish_name}
                          </div>
                          <div className="xs muted">₹{item.unit_price} each</div>
                        </div>
                      </div>
                      <strong className="small">₹{item.line_total}</strong>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="order-detail-section">
                <h3 className="order-section-label">Payment Details</h3>
                {selectedOrder.payment ? (
                  <div className="history-payment-card">
                    <div className="payment-receipt-row">
                      <span className="xs muted">Payment Method</span>
                      <strong className="small">
                        {formatPaymentMethod(selectedOrder.payment.method)}
                      </strong>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Payment Status</span>
                      <span className={getPaymentStatusMeta(selectedOrder.payment.status).pillClass}>
                        {getPaymentStatusMeta(selectedOrder.payment.status).label}
                      </span>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Payment Amount</span>
                      <strong className="small">₹{selectedOrder.payment.amount}</strong>
                    </div>
                    {selectedOrder.payment.transaction_ref && (
                      <div className="payment-receipt-row">
                        <span className="xs muted">Transaction Ref</span>
                        <code className="mono xs">{selectedOrder.payment.transaction_ref}</code>
                      </div>
                    )}
                    {selectedOrder.payment.method === "cod" &&
                      selectedOrder.payment.status === "PENDING" && (
                        <p className="xs muted" style={{ marginTop: "0.2rem" }}>
                          Pay cash when your order is delivered — awaiting cash collection.
                        </p>
                      )}
                  </div>
                ) : (
                  <div className="history-payment-empty">
                    <strong className="small">Payment details unavailable</strong>
                    <span className="xs muted">
                      No payment record was found for this order (for example, orders placed via REST or MCP checkout).
                    </span>
                  </div>
                )}
              </div>

              <div className="preview-totals">
                <div>
                  <span className="muted">Subtotal</span>
                  <span>₹{selectedOrder.subtotal_amount}</span>
                </div>
                <div>
                  <span className="muted">Delivery fee</span>
                  <span>₹{selectedOrder.delivery_fee}</span>
                </div>
                <div>
                  <span className="muted">Taxes</span>
                  <span>₹{selectedOrder.tax_amount}</span>
                </div>
                <div className="total-line">
                  <strong>Total</strong>
                  <strong>₹{selectedOrder.total_amount}</strong>
                </div>
              </div>
            </div>
          ) : loading && !data ? (
            <div className="skeleton-list" aria-busy="true" aria-label="Loading order history">
              {[0, 1, 2].map((idx) => (
                <div key={idx} className="skeleton-card">
                  <div className="skeleton-row">
                    <span className="skeleton skeleton-title" />
                    <span className="skeleton skeleton-pill" />
                  </div>
                  <span className="skeleton skeleton-line" />
                  <span className="skeleton skeleton-line short" />
                </div>
              ))}
            </div>
          ) : orders.length === 0 ? (
            <div className="panel-empty history-empty">
              <span className="history-empty-icon" aria-hidden="true">
                <PackageIcon size={26} />
              </span>
              <strong>
                {filter === "ALL"
                  ? "No orders yet"
                  : `No ${filter.toLowerCase()} orders`}
              </strong>
              <span>
                {filter === "ALL"
                  ? "Once you place an order with Twiggy Genie, it will appear here permanently with full receipt details."
                  : `You don't have any ${filter.toLowerCase()} orders yet. Switch to All to view your complete history.`}
              </span>
            </div>
          ) : (
            <div className={`order-history-list ${loading ? "is-refreshing" : ""}`}>
              {orders.map((order, idx) => (
                <button
                  key={order.id}
                  type="button"
                  className="order-card"
                  style={{ animationDelay: `${Math.min(idx, 6) * 35}ms` }}
                  onClick={() => setSelectedOrder(order)}
                >
                  <div className="order-card-top">
                    <div className="order-card-heading">
                      <span className="order-card-rest">{order.restaurant_name}</span>
                      <span className="mono xs muted">{order.order_number}</span>
                    </div>
                    <span className={statusPillClass(order.status)}>
                      {formatStatus(order.status)}
                    </span>
                  </div>

                  <div className="order-card-dishes">{dishSummary(order)}</div>

                  <div className="order-card-payment-row">
                    {order.payment ? (
                      <>
                        <span className={getPaymentStatusMeta(order.payment.status).pillClass}>
                          {getPaymentStatusMeta(order.payment.status).label}
                        </span>
                        <span className="xs muted">
                          {formatPaymentMethod(order.payment.method)}
                        </span>
                      </>
                    ) : (
                      <span className="xs muted">Payment details unavailable</span>
                    )}
                  </div>

                  <div className="order-card-bottom">
                    <span className="xs muted order-card-date">
                      <ClockIcon size={11} />
                      {formatOrderDate(order.placed_at)}
                    </span>
                    <div className="order-card-price-group">
                      <span className="xs muted">
                        {order.item_count} {order.item_count === 1 ? "item" : "items"}
                      </span>
                      <strong className="order-card-total">₹{order.total_amount}</strong>
                    </div>
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        {!selectedOrder && totalPages > 1 && (
          <div className="history-pagination">
            <button
              type="button"
              className="btn-ghost small"
              disabled={loading || page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              Previous
            </button>
            <span className="xs muted">
              Page {page} of {totalPages}
            </span>
            <button
              type="button"
              className="btn-ghost small"
              disabled={loading || !data?.has_more}
              onClick={() => setPage((p) => p + 1)}
            >
              Next
            </button>
          </div>
        )}
      </aside>
    </div>
  );
}
