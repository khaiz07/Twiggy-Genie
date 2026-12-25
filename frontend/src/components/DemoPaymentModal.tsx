import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type {
  ConfirmDemoPaymentResponse,
  DemoPaymentMethod,
  DemoPaymentRecord,
  OrderPreviewResponse,
} from "../types";
import {
  AlertTriangleIcon,
  BanknoteIcon,
  BrandLogoIcon,
  CheckCircleIcon,
  ClockIcon,
  CloseIcon,
  CreditCardIcon,
  HistoryIcon,
  LandmarkIcon,
  LockIcon,
  MapPinIcon,
  ReceiptIcon,
  ShieldCheckIcon,
  SmartphoneIcon,
} from "./Icons";

interface Props {
  preview: OrderPreviewResponse;
  highValueConfirmed: boolean;
  onOrderConfirmed: (result: ConfirmDemoPaymentResponse) => void;
  onOpenOrderHistory: () => void;
  onClose: () => void;
}

type PaymentStage =
  | "select"
  | "processing"
  | "payment_success_confirming"
  | "confirmed"
  | "failed"
  | "order_failed"
  | "cancelled";

const UPI_OPTIONS = [
  { id: "demo.user@twiggyupi", label: "demo.user@twiggyupi", note: "Default demo handle" },
  { id: "fastpay@demobank", label: "fastpay@demobank", note: "Instant simulated UPI" },
  { id: "genie.test@demoupi", label: "genie.test@demoupi", note: "Sandbox test handle" },
] as const;

const CARD_OPTIONS = [
  { id: "visa-4242", label: "Demo Card · •••• 4242", brand: "Visa Demo", note: "Always succeeds (test)", fails: false },
  { id: "rupay-1111", label: "Demo Card · •••• 1111", brand: "RuPay Demo", note: "Always succeeds (test)", fails: false },
  { id: "decline-0002", label: "Demo Card · •••• 0002", brand: "Test Decline", note: "Simulates card decline", fails: true },
] as const;

const BANK_OPTIONS = [
  { id: "demo-national", label: "Demo National Bank", code: "DNB" },
  { id: "saffron-metro", label: "Saffron Metro Bank", code: "SMB" },
  { id: "spice-state", label: "Spice State Bank", code: "SSB" },
  { id: "creamline-trust", label: "Creamline Trust Bank", code: "CTB" },
] as const;

function methodDisplayName(method: string): string {
  if (method === "upi") return "UPI (Simulated)";
  if (method === "card") return "Debit/Credit Card (Simulated)";
  if (method === "netbanking") return "Net Banking (Simulated)";
  if (method === "cod") return "Cash on Delivery";
  return "Demo Payment";
}

function formatTimestamp(iso?: string | null): string {
  if (!iso) return new Date().toLocaleString();
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return iso;
  try {
    return new Date(ts).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      year: "numeric",
      hour: "numeric",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return iso;
  }
}

export default function DemoPaymentModal({
  preview,
  highValueConfirmed,
  onOrderConfirmed,
  onOpenOrderHistory,
  onClose,
}: Props) {
  const [method, setMethod] = useState<DemoPaymentMethod>("upi");
  const [selectedUpi, setSelectedUpi] = useState<string>(UPI_OPTIONS[0].id);
  const [selectedCard, setSelectedCard] = useState<string>(CARD_OPTIONS[0].id);
  const [selectedBank, setSelectedBank] = useState<string>(BANK_OPTIONS[0].id);
  const [simulateFailure, setSimulateFailure] = useState(false);

  const [stage, setStage] = useState<PaymentStage>("select");
  const [processingLabel, setProcessingLabel] = useState("Authorizing demo payment...");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [activePayment, setActivePayment] = useState<DemoPaymentRecord | null>(null);
  const [confirmedResult, setConfirmedResult] = useState<ConfirmDemoPaymentResponse | null>(null);
  const [closing, setClosing] = useState(false);

  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const isLocked = stage === "processing" || stage === "payment_success_confirming";

  const requestClose = useCallback(async () => {
    if (isLocked || closing) return;
    if (stage === "select" && activePayment && activePayment.status === "PENDING") {
      try {
        await api.cancelDemoPayment(activePayment.id);
      } catch {
        // ignore cancel failure when dismissing
      }
    }
    setClosing(true);
    window.setTimeout(() => {
      onClose();
    }, 200);
  }, [activePayment, closing, isLocked, onClose, stage]);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !isLocked) {
        void requestClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isLocked, requestClose]);

  function resolveProviderLabel(): string {
    if (method === "cod") {
      return "Cash on Delivery";
    }
    if (method === "upi") {
      return `Demo UPI · ${selectedUpi}`;
    }
    if (method === "card") {
      const card = CARD_OPTIONS.find((c) => c.id === selectedCard) ?? CARD_OPTIONS[0];
      return card.label;
    }
    const bank = BANK_OPTIONS.find((b) => b.id === selectedBank) ?? BANK_OPTIONS[0];
    return `Demo Net Banking · ${bank.label}`;
  }

  function shouldSimulateDecline(): boolean {
    if (method === "cod") return false;
    if (simulateFailure) return true;
    if (method === "card") {
      const card = CARD_OPTIONS.find((c) => c.id === selectedCard);
      return Boolean(card?.fails);
    }
    return false;
  }

  async function handlePay() {
    if (submittingRef.current || isLocked) return;
    submittingRef.current = true;
    setErrorMsg(null);
    setStage("processing");
    const isCod = method === "cod";
    setProcessingLabel(
      isCod ? "Placing your order..." : "Initiating secure demo payment..."
    );

    try {
      const initiated = await api.initiateDemoPayment({
        confirmation_id: preview.confirmation_id,
        method,
        provider_label: resolveProviderLabel(),
        high_value_confirmed: highValueConfirmed,
      });
      if (!mountedRef.current) return;
      setActivePayment(initiated);
      setProcessingLabel(
        isCod
          ? "Placing your order..."
          : `Processing ${methodDisplayName(method)}...`
      );

      // Short realistic simulated delay for online demo payments (no real payment network calls).
      await new Promise((resolve) => window.setTimeout(resolve, isCod ? 450 : 1250));
      if (!mountedRef.current) return;

      const decline = shouldSimulateDecline();
      if (!decline && !isCod) {
        setProcessingLabel("Finalizing payment & confirming your order...");
      }

      const result = await api.confirmDemoPayment(initiated.id, {
        confirmation_id: preview.confirmation_id,
        simulate_failure: decline,
      });
      if (!mountedRef.current) return;

      setActivePayment(result.payment);

      if (result.payment.status === "FAILED") {
        setErrorMsg(
          result.payment.failure_reason ||
            "Simulated payment failed. No order was placed and your cart is unchanged."
        );
        setStage("failed");
        return;
      }

      if (result.payment.method === "cod" && result.order) {
        setConfirmedResult(result);
        setStage("confirmed");
        onOrderConfirmed(result);
        return;
      }

      if (result.payment.status === "SUCCEEDED" && result.order) {
        setStage("payment_success_confirming");
        await new Promise((resolve) => window.setTimeout(resolve, 650));
        if (!mountedRef.current) return;
        setConfirmedResult(result);
        setStage("confirmed");
        onOrderConfirmed(result);
        return;
      }

      setErrorMsg("Payment status could not be finalized into a confirmed order.");
      setStage("order_failed");
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.code === "PAYMENT_SUCCEEDED_ORDER_FAILED") {
        const paymentObj = err.details?.payment as DemoPaymentRecord | undefined;
        if (paymentObj) {
          setActivePayment(paymentObj);
        }
        setErrorMsg(err.message);
        setStage("order_failed");
        return;
      }
      setErrorMsg(err instanceof Error ? err.message : "Could not complete demo payment.");
      setStage("failed");
    } finally {
      submittingRef.current = false;
    }
  }

  async function handleCancelPayment() {
    if (isLocked) return;
    if (activePayment && activePayment.status === "PENDING") {
      try {
        const cancelled = await api.cancelDemoPayment(activePayment.id);
        setActivePayment(cancelled);
        setStage("cancelled");
        setErrorMsg("Demo payment cancelled. No order was placed and your cart is unchanged.");
        return;
      } catch {
        // fall through to close
      }
    }
    void requestClose();
  }

  const displayAmount = activePayment?.amount ?? preview.total_amount;

  return (
    <div
      className={`payment-overlay ${closing ? "is-closing" : ""}`}
      role="dialog"
      aria-modal="true"
      aria-label="Twiggy Genie Demo Payment Gateway"
      onClick={() => {
        if (!isLocked) void requestClose();
      }}
    >
      <div
        className={`payment-modal ${closing ? "is-closing" : ""}`}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="payment-header">
          <div className="payment-brand">
            <span className="brand-mark">
              <BrandLogoIcon size={18} />
            </span>
            <div>
              <div className="payment-brand-row">
                <strong>Twiggy Genie Pay</strong>
                <span className="demo-badge">DEMO PAYMENT</span>
              </div>
              <span className="xs muted">
                <LockIcon size={11} /> Simulated checkout · No real money or banking data used
              </span>
            </div>
          </div>
          {!isLocked && (
            <button
              type="button"
              className="btn-ghost btn-icon"
              onClick={() => void requestClose()}
              aria-label="Close payment gateway"
            >
              <CloseIcon size={16} />
            </button>
          )}
        </header>

        <div className="payment-body">
          {/* Left: Payment Summary */}
          <aside className="payment-summary">
            <div className="payment-summary-head">
              <ReceiptIcon size={15} />
              <span>Order Summary</span>
            </div>

            <div className="payment-rest-box">
              <strong>{preview.restaurant.name}</strong>
              <span className="xs muted">
                {preview.restaurant.cuisine} · {preview.restaurant.city}
              </span>
              <span className="xs muted payment-address">
                <MapPinIcon size={11} />
                {preview.delivery_address}
              </span>
            </div>

            <ul className="payment-items">
              {preview.items.map((item) => (
                <li key={item.dish_id}>
                  <span>
                    <strong>{item.quantity}×</strong> {item.dish_name}
                  </span>
                  <span>₹{item.line_total}</span>
                </li>
              ))}
            </ul>

            <div className="payment-totals">
              <div>
                <span className="muted">Subtotal</span>
                <span>₹{preview.subtotal_amount}</span>
              </div>
              <div>
                <span className="muted">Delivery fee</span>
                <span>₹{preview.delivery_fee}</span>
              </div>
              <div>
                <span className="muted">Taxes</span>
                <span>₹{preview.tax_amount}</span>
              </div>
              <div>
                <span className="muted">Estimated ETA</span>
                <span className="pill neutral">
                  <ClockIcon size={11} />
                  {preview.eta_minutes} min
                </span>
              </div>
              <div className="total-line">
                <strong>Payable Total</strong>
                <strong className="payment-total-value">₹{displayAmount}</strong>
              </div>
            </div>

            <div className="payment-safety-note">
              <ShieldCheckIcon size={14} />
              <span>Amount is verified strictly from your server order preview. Client price edits are rejected.</span>
            </div>
          </aside>

          {/* Right: Interactive Stages */}
          <section className="payment-stage">
            {stage === "select" && (
              <div className="stack">
                <div className="demo-notice" role="note">
                  <ShieldCheckIcon size={16} />
                  <span>
                    <strong>Simulated payment only:</strong> Do not enter real card numbers, UPI PINs, or bank credentials. Select any demo option below to simulate checkout.
                  </span>
                </div>

                <div>
                  <h3 className="payment-section-title">Choose payment method</h3>
                  <div className="payment-method-tabs" role="tablist" aria-label="Demo payment method">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={method === "upi"}
                      className={`payment-method-tab ${method === "upi" ? "active" : ""}`}
                      onClick={() => setMethod("upi")}
                    >
                      <SmartphoneIcon size={16} />
                      <span>UPI</span>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={method === "card"}
                      className={`payment-method-tab ${method === "card" ? "active" : ""}`}
                      onClick={() => setMethod("card")}
                    >
                      <CreditCardIcon size={16} />
                      <span>Card</span>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={method === "netbanking"}
                      className={`payment-method-tab ${method === "netbanking" ? "active" : ""}`}
                      onClick={() => setMethod("netbanking")}
                    >
                      <LandmarkIcon size={16} />
                      <span>Net Banking</span>
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={method === "cod"}
                      className={`payment-method-tab ${method === "cod" ? "active" : ""}`}
                      onClick={() => setMethod("cod")}
                    >
                      <BanknoteIcon size={16} />
                      <span>Cash on Delivery</span>
                    </button>
                  </div>
                </div>

                {method === "upi" && (
                  <div className="payment-options" role="radiogroup" aria-label="Simulated UPI handles">
                    {UPI_OPTIONS.map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        role="radio"
                        aria-checked={selectedUpi === opt.id}
                        className={`payment-option ${selectedUpi === opt.id ? "selected" : ""}`}
                        onClick={() => setSelectedUpi(opt.id)}
                      >
                        <span className="payment-radio" aria-hidden="true" />
                        <span className="grow">
                          <strong className="mono small">{opt.label}</strong>
                          <span className="xs muted block">{opt.note}</span>
                        </span>
                        <span className="pill subtle">Simulated</span>
                      </button>
                    ))}
                  </div>
                )}

                {method === "card" && (
                  <div className="payment-options" role="radiogroup" aria-label="Simulated demo cards">
                    {CARD_OPTIONS.map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        role="radio"
                        aria-checked={selectedCard === opt.id}
                        className={`payment-option ${selectedCard === opt.id ? "selected" : ""}`}
                        onClick={() => setSelectedCard(opt.id)}
                      >
                        <span className="payment-radio" aria-hidden="true" />
                        <span className="grow">
                          <strong className="small">{opt.label}</strong>
                          <span className="xs muted block">
                            {opt.brand} · {opt.note}
                          </span>
                        </span>
                        <span className={`pill ${opt.fails ? "closed" : "open"}`}>
                          {opt.fails ? "Decline test" : "Success test"}
                        </span>
                      </button>
                    ))}
                  </div>
                )}

                {method === "netbanking" && (
                  <div className="payment-bank-grid" role="radiogroup" aria-label="Fictional demo banks">
                    {BANK_OPTIONS.map((bank) => (
                      <button
                        key={bank.id}
                        type="button"
                        role="radio"
                        aria-checked={selectedBank === bank.id}
                        className={`payment-bank-card ${selectedBank === bank.id ? "selected" : ""}`}
                        onClick={() => setSelectedBank(bank.id)}
                      >
                        <span className="bank-code">{bank.code}</span>
                        <span className="small" style={{ fontWeight: 600 }}>
                          {bank.label}
                        </span>
                      </button>
                    ))}
                  </div>
                )}

                {method === "cod" && (
                  <div className="cod-info-card" role="note">
                    <span className="cod-icon-wrap" aria-hidden="true">
                      <BanknoteIcon size={22} />
                    </span>
                    <div className="stack-xs">
                      <div className="cod-title-row">
                        <strong>Cash on Delivery</strong>
                        <span className="pill warn">Payment Pending</span>
                      </div>
                      <p className="small">Pay cash when your order is delivered.</p>
                      <p className="xs muted">
                        No card, UPI, or bank details required. Your order will be confirmed with payment status set to <strong>Pending</strong> until cash is collected.
                      </p>
                    </div>
                  </div>
                )}

                {method !== "cod" && (
                  <label className="payment-toggle">
                    <input
                      type="checkbox"
                      checked={simulateFailure}
                      onChange={(e) => setSimulateFailure(e.target.checked)}
                    />
                    <span>Simulate payment failure (demo test mode)</span>
                  </label>
                )}

                <div className="payment-cta-group">
                  <button
                    type="button"
                    className="btn-primary full payment-pay-btn"
                    onClick={() => void handlePay()}
                  >
                    {method === "cod" ? (
                      <>
                        <BanknoteIcon size={16} />
                        Place Order
                      </>
                    ) : (
                      <>
                        <LockIcon size={15} />
                        Pay ₹{preview.total_amount}
                      </>
                    )}
                  </button>
                  <button
                    type="button"
                    className="btn-ghost full"
                    onClick={() => void handleCancelPayment()}
                  >
                    Cancel &amp; Return to Order
                  </button>
                </div>
              </div>
            )}

            {(stage === "processing" || stage === "payment_success_confirming") && (
              <div className="payment-status-view" role="status" aria-live="polite">
                {stage === "processing" ? (
                  method === "cod" ? (
                    <>
                      <div className="payment-spinner-wrap" aria-hidden="true">
                        <span className="payment-spinner-ring" />
                      </div>
                      <h3>Placing your order...</h3>
                      <span className="pill subtle">₹{displayAmount} · Cash on Delivery</span>
                      <p className="xs muted">Confirming your order with the restaurant. Cash is payable on delivery.</p>
                    </>
                  ) : (
                    <>
                      <div className="payment-spinner-wrap" aria-hidden="true">
                        <span className="payment-spinner-ring" />
                        <LockIcon size={20} />
                      </div>
                      <h3>Processing Demo Payment</h3>
                      <p className="small muted">{processingLabel}</p>
                      <span className="pill subtle">₹{displayAmount} · {methodDisplayName(method)}</span>
                      <p className="xs muted">Please do not close this window while your simulated payment completes.</p>
                    </>
                  )
                ) : (
                  <>
                    <div className="payment-success-icon" aria-hidden="true">
                      <CheckCircleIcon size={30} />
                    </div>
                    <h3>Payment Successful</h3>
                    <p className="small muted">Confirming your order with the restaurant...</p>
                    {activePayment && (
                      <span className="mono xs muted">{activePayment.transaction_ref}</span>
                    )}
                  </>
                )}
              </div>
            )}

            {stage === "confirmed" && confirmedResult?.order && (() => {
              const isCodConfirmed = confirmedResult.payment.method === "cod";
              return (
                <div className="payment-confirmed-view" role="status" aria-live="polite">
                  {isCodConfirmed ? (
                    <div className="cod-confirmed-banner">
                      <span className="cod-icon-wrap small" aria-hidden="true">
                        <BanknoteIcon size={20} />
                      </span>
                      <div>
                        <div className="cod-banner-title">Order Confirmed</div>
                        <div className="xs" style={{ color: "#92400e", fontWeight: 600 }}>
                          Cash on Delivery — Payment Pending
                        </div>
                      </div>
                    </div>
                  ) : (
                    <div className="payment-success-banner">
                      <span className="payment-success-icon small" aria-hidden="true">
                        <CheckCircleIcon size={22} />
                      </span>
                      <div>
                        <div className="payment-banner-title">Payment Successful</div>
                        <div className="xs muted">
                          Demo transaction recorded · No real money was charged
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="payment-receipt-card">
                    <div className="payment-receipt-row">
                      <span className="xs muted">Order Status</span>
                      <span className="pill open">Order Confirmed</span>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Order ID</span>
                      <strong className="mono small">{confirmedResult.order.order_number}</strong>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Payment Method</span>
                      <span className="small">{methodDisplayName(confirmedResult.payment.method)}</span>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Payment Status</span>
                      <span className={isCodConfirmed ? "pill warn" : "pill open"}>
                        {isCodConfirmed ? "Pending" : "Paid"}
                      </span>
                    </div>
                    {!isCodConfirmed && (
                      <div className="payment-receipt-row">
                        <span className="xs muted">Transaction Ref</span>
                        <code className="mono xs">{confirmedResult.payment.transaction_ref}</code>
                      </div>
                    )}
                    <div className="payment-receipt-row">
                      <span className="xs muted">
                        {isCodConfirmed ? "Amount Due on Delivery" : "Amount Paid (Demo)"}
                      </span>
                      <strong className="small">₹{confirmedResult.payment.amount}</strong>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Timestamp</span>
                      <span className="xs">
                        {formatTimestamp(
                          isCodConfirmed
                            ? confirmedResult.order.placed_at
                            : confirmedResult.payment.completed_at
                        )}
                      </span>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Estimated Delivery</span>
                      <span className="pill neutral">
                        <ClockIcon size={11} />
                        {confirmedResult.order.eta_minutes} min
                      </span>
                    </div>
                  </div>

                  {isCodConfirmed && (
                    <p className="xs muted" style={{ textAlign: "center" }}>
                      Pay ₹{confirmedResult.payment.amount} in cash when your order is delivered.
                    </p>
                  )}

                  <div className="payment-cta-group">
                    <button
                      type="button"
                      className="btn-primary full"
                      onClick={() => {
                        void requestClose();
                      }}
                    >
                      Track Live Order
                    </button>
                    <button
                      type="button"
                      className="btn-ghost full"
                      onClick={() => {
                        onClose();
                        onOpenOrderHistory();
                      }}
                    >
                      <HistoryIcon size={14} />
                      View Order History
                    </button>
                  </div>
                </div>
              );
            })()}

            {(stage === "failed" || stage === "cancelled") && (
              <div className="payment-status-view" role="alert">
                <div className="payment-error-icon" aria-hidden="true">
                  <AlertTriangleIcon size={28} />
                </div>
                <h3>{stage === "cancelled" ? "Payment Cancelled" : "Payment Failed"}</h3>
                <p className="small muted">{errorMsg}</p>
                {activePayment && (
                  <span className="mono xs muted">Ref: {activePayment.transaction_ref}</span>
                )}
                <div className="payment-cta-group" style={{ width: "100%" }}>
                  {stage === "failed" && (
                    <button
                      type="button"
                      className="btn-primary full"
                      onClick={() => {
                        setErrorMsg(null);
                        setSimulateFailure(false);
                        setActivePayment(null);
                        setStage("select");
                      }}
                    >
                      Try Again
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-ghost full"
                    onClick={() => void requestClose()}
                  >
                    Back to Order Preview
                  </button>
                </div>
              </div>
            )}

            {stage === "order_failed" && (
              <div className="payment-status-view" role="alert">
                <div className="payment-error-icon warn" aria-hidden="true">
                  <AlertTriangleIcon size={28} />
                </div>
                <h3>Order Not Confirmed</h3>
                <p className="small muted">
                  {errorMsg ||
                    "Your demo payment succeeded, but the order could not be confirmed. No order was placed and no real money was charged."}
                </p>
                {activePayment && (
                  <div className="payment-receipt-card" style={{ width: "100%", textAlign: "left" }}>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Demo Payment</span>
                      <span className="pill warn">Succeeded (Reversal flagged)</span>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Transaction Ref</span>
                      <code className="mono xs">{activePayment.transaction_ref}</code>
                    </div>
                    <div className="payment-receipt-row">
                      <span className="xs muted">Amount</span>
                      <strong className="small">₹{activePayment.amount}</strong>
                    </div>
                  </div>
                )}
                <button
                  type="button"
                  className="btn-ghost full"
                  onClick={() => void requestClose()}
                >
                  Return to Cart &amp; Re-preview
                </button>
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
