import { useEffect, useState, type FormEvent } from "react";
import { SUPPORTED_CITIES, api, setStoredToken } from "../api/client";
import type { Diet, UserProfile } from "../types";
import {
  AlertTriangleIcon,
  ArrowLeftIcon,
  BrandLogoIcon,
  CheckCircleIcon,
  ClockIcon,
  ShieldCheckIcon,
  SparkleIcon,
  UtensilsIcon,
} from "./Icons";

interface Props {
  onAuthenticated: (profile: UserProfile) => void;
}

type AuthView = "eval" | "login" | "register" | "forgot" | "reset";

interface ForgotResult {
  message: string;
  expiresInMinutes: number;
  expiresAt: string | null;
  resetToken: string | null;
  resetLink: string | null;
}

const KNOWN_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

function formatAllergen(alg: string): string {
  return alg.replace(/_/g, " ");
}

function readResetTokenFromUrl(): string | null {
  try {
    const params = new URLSearchParams(window.location.search);
    const raw = params.get("reset_token");
    if (raw && raw.trim().startsWith("rst_") && raw.trim().length > 4) {
      return raw.trim();
    }
    return null;
  } catch {
    return null;
  }
}

function clearResetTokenFromUrl(): void {
  try {
    const url = new URL(window.location.href);
    if (url.searchParams.has("reset_token")) {
      url.searchParams.delete("reset_token");
      const next = `${url.pathname}${url.search}${url.hash}`;
      window.history.replaceState({}, document.title, next || "/");
    }
  } catch {
    // ignore history errors
  }
}

function formatExpiryTime(iso: string | null, fallbackMinutes: number): string {
  if (!iso) return `Expires in ${fallbackMinutes} min`;
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return `Expires in ${fallbackMinutes} min`;
  try {
    const time = new Date(ts).toLocaleTimeString(undefined, {
      hour: "numeric",
      minute: "2-digit",
    });
    return `Expires in ${fallbackMinutes} min (at ${time})`;
  } catch {
    return `Expires in ${fallbackMinutes} min`;
  }
}

export default function AuthModal({ onAuthenticated }: Props) {
  const [tab, setTab] = useState<AuthView>(() => (readResetTokenFromUrl() ? "reset" : "eval"));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Shared profile fields
  const [city, setCity] = useState<string>("Bengaluru");
  const [diet, setDiet] = useState<Diet>("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [budget, setBudget] = useState<string>("500");

  // Login / Register fields
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [address, setAddress] = useState("");

  // Forgot / Reset Password fields
  const [forgotResult, setForgotResult] = useState<ForgotResult | null>(null);
  const [copiedLink, setCopiedLink] = useState(false);
  const [resetToken, setResetToken] = useState<string>(() => readResetTokenFromUrl() ?? "");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [resetSuccessMsg, setResetSuccessMsg] = useState<string | null>(null);

  useEffect(() => {
    const urlToken = readResetTokenFromUrl();
    if (urlToken) {
      setResetToken(urlToken);
      setTab("reset");
      setError(null);
      setResetSuccessMsg(null);
      clearResetTokenFromUrl();
    }
  }, []);

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  }

  function switchTab(next: AuthView) {
    setTab(next);
    setError(null);
    if (next !== "forgot") {
      setCopiedLink(false);
    }
    if (next !== "reset") {
      setResetSuccessMsg(null);
    }
  }

  function openResetWithToken(token: string) {
    setResetToken(token);
    setNewPassword("");
    setConfirmPassword("");
    setResetSuccessMsg(null);
    setError(null);
    setTab("reset");
  }

  async function handleCopyResetLink(relativeLink: string) {
    const fullUrl = `${window.location.origin}${relativeLink}`;
    try {
      await navigator.clipboard.writeText(fullUrl);
      setCopiedLink(true);
      window.setTimeout(() => setCopiedLink(false), 2000);
    } catch {
      setCopiedLink(false);
    }
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);

    if (tab === "forgot") {
      setForgotResult(null);
      setCopiedLink(false);
      setBusy(true);
      try {
        const res = await api.forgotPassword(email.trim());
        setForgotResult({
          message: res.message,
          expiresInMinutes: res.expires_in_minutes,
          expiresAt: res.expires_at,
          resetToken: res.reset_token,
          resetLink: res.reset_link,
        });
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not generate reset link.");
      } finally {
        setBusy(false);
      }
      return;
    }

    if (tab === "reset") {
      if (!resetToken.trim().startsWith("rst_")) {
        setError("Missing or invalid reset link. Please generate a new reset link.");
        return;
      }
      if (newPassword.length < 8) {
        setError("New password must be at least 8 characters long.");
        return;
      }
      if (newPassword !== confirmPassword) {
        setError("New password and confirm password do not match.");
        return;
      }
      setBusy(true);
      try {
        const res = await api.resetPassword(resetToken.trim(), newPassword, confirmPassword);
        setResetSuccessMsg(res.message);
        setNewPassword("");
        setConfirmPassword("");
        setPassword("");
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not reset password.");
      } finally {
        setBusy(false);
      }
      return;
    }

    setBusy(true);
    try {
      const parsedBudget = budget.trim() ? Number(budget) : null;
      if (tab === "eval") {
        const { token } = await api.evalToken({
          diet,
          allergens,
          city,
          budget: parsedBudget && parsedBudget > 0 ? Math.floor(parsedBudget) : null,
        });
        setStoredToken(token);
        const profile = await api.getProfile();
        onAuthenticated(profile);
      } else if (tab === "login") {
        const { token, user } = await api.login(email, password);
        setStoredToken(token);
        onAuthenticated(user);
      } else {
        const { token, user } = await api.register({
          email,
          password,
          full_name: fullName || "User",
          city,
          address: address || `${city} City Center`,
          diet,
          allergens,
          default_budget: parsedBudget && parsedBudget > 0 ? Math.floor(parsedBudget) : null,
        });
        setStoredToken(token);
        onAuthenticated(user);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setBusy(false);
    }
  }

  const isPrimaryTab = tab === "eval" || tab === "login" || tab === "register";

  const heading =
    tab === "eval"
      ? "Start a quick ordering session"
      : tab === "login"
        ? "Welcome back"
        : tab === "register"
          ? "Create your account"
          : tab === "forgot"
            ? "Reset your password"
            : "Choose a new password";

  const subtitle =
    tab === "eval"
      ? "Creates an isolated profile with your city, diet, and allergen rules."
      : tab === "login"
        ? "Sign in to access your saved profile, live cart, and chat history."
        : tab === "register"
          ? "Set up your delivery preferences and safety guardrails."
          : tab === "forgot"
            ? "Enter your registered email to generate a single-use demo reset link."
            : "Create a strong password (minimum 8 characters) to regain access.";

  return (
    <div className="auth-backdrop">
      <div className="auth-shell">
        <aside className="auth-hero">
          <div className="auth-hero-brand">
            <span className="brand-mark">
              <BrandLogoIcon size={20} />
            </span>
            <div>
              <span className="auth-hero-tag">Smart Dining Concierge</span>
              <h1>Twiggy Genie</h1>
            </div>
          </div>

          <div className="auth-hero-copy">
            <h2>Your food choices, made smarter and safer.</h2>
            <p>
              Discover delicious dishes across six cities through natural conversation. Enjoy accurate restaurant information, intelligent recommendations, and secure ordering powered by verified MCP tools.
            </p>
          </div>

          <ul className="auth-features">
            <li>
              <span className="auth-feature-icon"><UtensilsIcon size={15} /></span>
              <span>
                <span className="auth-feature-title">Live Menus &amp; Accurate ETAs</span>
                Explore real restaurant availability, menu prices, and delivery estimates based on preparation time and travel distance.
              </span>
            </li>
            <li>
              <span className="auth-feature-icon"><ShieldCheckIcon size={15} /></span>
              <span>
                <span className="auth-feature-title">Dietary &amp; Allergen Protection</span>
                Enjoy server-side enforcement of vegetarian, Jain, eggetarian, and allergen preferences throughout ordering.
              </span>
            </li>
            <li>
              <span className="auth-feature-icon"><SparkleIcon size={15} /></span>
              <span>
                <span className="auth-feature-title">Explicit Order Confirmation</span>
                Review your order before placing it, with an additional confirmation for orders exceeding ₹2,000.
              </span>
            </li>
          </ul>
        </aside>

        <section className="auth-card">
          <div className="auth-card-head">
            <h2>{heading}</h2>
            <p>{subtitle}</p>
          </div>

          {isPrimaryTab ? (
            <div className="tabs" role="tablist" aria-label="Authentication mode">
              <button
                type="button"
                role="tab"
                aria-selected={tab === "eval"}
                className={tab === "eval" ? "active" : ""}
                onClick={() => switchTab("eval")}
              >
                Quick Profile
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === "login"}
                className={tab === "login" ? "active" : ""}
                onClick={() => switchTab("login")}
              >
                Sign In
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === "register"}
                className={tab === "register" ? "active" : ""}
                onClick={() => switchTab("register")}
              >
                Register
              </button>
            </div>
          ) : (
            <div className="auth-back-row">
              <button
                type="button"
                className="auth-inline-link"
                onClick={() => switchTab("login")}
              >
                <ArrowLeftIcon size={14} />
                Back to Sign In
              </button>
              <span className="pill warn">Demo Mode</span>
            </div>
          )}

          {tab === "forgot" ? (
            <form onSubmit={handleSubmit} className="stack">
              <div className="demo-notice" role="note">
                <ShieldCheckIcon size={16} />
                <span>
                  <strong>Demo password-reset flow:</strong> No email is sent. For registered accounts, a single-use reset link valid for 15 minutes appears directly below.
                </span>
              </div>

              <label>
                Registered Email
                <input
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
                />
              </label>

              {error && (
                <div className="alert error" role="alert">
                  <AlertTriangleIcon size={15} />
                  <span>{error}</span>
                </div>
              )}

              <button type="submit" className="btn-primary full" disabled={busy}>
                {busy ? "Generating..." : "Generate Reset Link"}
              </button>

              {forgotResult && (
                forgotResult.resetLink && forgotResult.resetToken ? (
                  <div className="reset-link-card" role="status" aria-live="polite">
                    <div className="reset-link-head">
                      <CheckCircleIcon size={16} />
                      <strong>Demo reset link ready</strong>
                    </div>
                    <p className="xs muted">{forgotResult.message}</p>
                    <div className="reset-link-meta">
                      <span className="pill neutral">
                        <ClockIcon size={11} />
                        {formatExpiryTime(forgotResult.expiresAt, forgotResult.expiresInMinutes)}
                      </span>
                      <span className="pill subtle">Single-use</span>
                    </div>
                    <a
                      className="reset-link-url mono"
                      href={forgotResult.resetLink}
                      onClick={(e) => {
                        e.preventDefault();
                        openResetWithToken(forgotResult.resetToken!);
                      }}
                    >
                      {`${window.location.origin}${forgotResult.resetLink}`}
                    </a>
                    <div className="row-actions">
                      <button
                        type="button"
                        className="btn-primary"
                        onClick={() => openResetWithToken(forgotResult.resetToken!)}
                      >
                        Reset Password Now
                      </button>
                      <button
                        type="button"
                        className="btn-ghost small"
                        onClick={() => void handleCopyResetLink(forgotResult.resetLink!)}
                      >
                        {copiedLink ? "Copied!" : "Copy Link"}
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="alert warn" role="status" aria-live="polite">
                    <AlertTriangleIcon size={15} />
                    <span>{forgotResult.message}</span>
                  </div>
                )
              )}
            </form>
          ) : tab === "reset" ? (
            resetSuccessMsg ? (
              <div className="stack">
                <div className="reset-success-card" role="status" aria-live="polite">
                  <span className="reset-success-icon" aria-hidden="true">
                    <CheckCircleIcon size={24} />
                  </span>
                  <h3>Password updated</h3>
                  <p className="small muted">{resetSuccessMsg}</p>
                </div>
                <button
                  type="button"
                  className="btn-primary full"
                  onClick={() => {
                    setResetToken("");
                    setForgotResult(null);
                    switchTab("login");
                  }}
                >
                  Return to Sign In
                </button>
              </div>
            ) : (
              <form onSubmit={handleSubmit} className="stack">
                <div className="demo-notice" role="note">
                  <ShieldCheckIcon size={16} />
                  <span>
                    <strong>Single-use secure link:</strong> Your password will be hashed with Argon2id and this reset link will be invalidated immediately after use.
                  </span>
                </div>

                <label>
                  New Password
                  <input
                    type="password"
                    required
                    minLength={8}
                    maxLength={128}
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder="Minimum 8 characters"
                  />
                </label>

                <label>
                  Confirm Password
                  <input
                    type="password"
                    required
                    minLength={8}
                    maxLength={128}
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder="Re-enter your new password"
                  />
                </label>

                {error && (
                  <div className="alert error" role="alert">
                    <AlertTriangleIcon size={15} />
                    <span>{error}</span>
                  </div>
                )}

                <button type="submit" className="btn-primary full" disabled={busy}>
                  {busy ? "Updating password..." : "Update Password"}
                </button>
              </form>
            )
          ) : (
            <form onSubmit={handleSubmit} className="stack">
              {tab !== "eval" && (
                <>
                  <label>
                    Email
                    <input
                      type="email"
                      required
                      autoComplete="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="you@example.com"
                    />
                  </label>
                  <label>
                    <span className="auth-label-row">
                      <span>Password</span>
                      {tab === "login" && (
                        <button
                          type="button"
                          className="auth-inline-link"
                          onClick={() => {
                            setForgotResult(null);
                            switchTab("forgot");
                          }}
                        >
                          Forgot Password?
                        </button>
                      )}
                    </span>
                    <input
                      type="password"
                      required
                      minLength={8}
                      autoComplete={tab === "login" ? "current-password" : "new-password"}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Minimum 8 characters"
                    />
                  </label>
                </>
              )}

              {tab === "register" && (
                <>
                  <label>
                    Full Name
                    <input type="text" value={fullName} onChange={(e) => setFullName(e.target.value)} placeholder="Your name" />
                  </label>
                  <label>
                    Delivery Address
                    <input type="text" value={address} onChange={(e) => setAddress(e.target.value)} placeholder={`${city} City Center`} />
                  </label>
                </>
              )}

              {tab !== "login" && (
                <>
                  <div className="row-2">
                    <label>
                      City
                      <select value={city} onChange={(e) => setCity(e.target.value)}>
                        {SUPPORTED_CITIES.map((c) => (
                          <option key={c} value={c}>{c}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Diet
                      <select value={diet} onChange={(e) => setDiet(e.target.value as Diet)}>
                        <option value="veg">Veg</option>
                        <option value="jain">Jain</option>
                        <option value="eggetarian">Eggetarian</option>
                        <option value="nonveg">Non-Veg</option>
                      </select>
                    </label>
                  </div>
                  <label>
                    Default Budget (₹, soft warning)
                    <input type="number" min={1} value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="500" />
                  </label>
                  <fieldset className="allergen-group">
                    <legend>
                      <ShieldCheckIcon size={13} />
                      Allergens to strictly block
                    </legend>
                    <div className="chip-grid">
                      {KNOWN_ALLERGENS.map((alg) => {
                        const selected = allergens.includes(alg);
                        return (
                          <button
                            key={alg}
                            type="button"
                            aria-pressed={selected}
                            className={selected ? "chip selected" : "chip"}
                            onClick={() => toggleAllergen(alg)}
                          >
                            {selected ? `✓ ${formatAllergen(alg)}` : formatAllergen(alg)}
                          </button>
                        );
                      })}
                    </div>
                    <p className={allergens.length > 0 ? "allergen-summary active" : "allergen-summary"}>
                      {allergens.length > 0
                        ? `Blocking (${allergens.length}): ${allergens.map(formatAllergen).join(", ")}`
                        : "No allergens selected — click chips above to block them."}
                    </p>
                  </fieldset>
                </>
              )}

              {error && (
                <div className="alert error" role="alert">
                  <AlertTriangleIcon size={15} />
                  <span>{error}</span>
                </div>
              )}

              <button type="submit" className="btn-primary full" disabled={busy}>
                {busy
                  ? "Connecting..."
                  : tab === "eval"
                    ? "Start Ordering Session"
                    : tab === "login"
                      ? "Sign In"
                      : "Create Account"}
              </button>
            </form>
          )}
        </section>
      </div>
    </div>
  );
}
