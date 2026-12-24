import { useState, type FormEvent } from "react";
import { SUPPORTED_CITIES, api, setStoredToken } from "../api/client";
import type { Diet, UserProfile } from "../types";
import {
  AlertTriangleIcon,
  BrandLogoIcon,
  ShieldCheckIcon,
  SparkleIcon,
  UtensilsIcon,
} from "./Icons";

interface Props {
  onAuthenticated: (profile: UserProfile) => void;
}

const KNOWN_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

function formatAllergen(alg: string): string {
  return alg.replace(/_/g, " ");
}

export default function AuthModal({ onAuthenticated }: Props) {
  const [tab, setTab] = useState<"eval" | "login" | "register">("eval");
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

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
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
            <h2>Thoughtful food ordering, protected by real guardrails.</h2>
            <p>
              Discover dishes across six cities in natural language, backed by verified MCP tools and strict server-side safety enforcement.
            </p>
          </div>

          <ul className="auth-features">
            <li>
              <span className="auth-feature-icon"><UtensilsIcon size={15} /></span>
              <span>
                <span className="auth-feature-title">Live Menus &amp; Accurate ETAs</span>
                Real restaurant availability, prices, and prep-plus-travel delivery estimates.
              </span>
            </li>
            <li>
              <span className="auth-feature-icon"><ShieldCheckIcon size={15} /></span>
              <span>
                <span className="auth-feature-title">Dietary &amp; Allergen Guardrails</span>
                Deterministic veg, Jain, eggetarian, and allergen enforcement on every mutation.
              </span>
            </li>
            <li>
              <span className="auth-feature-icon"><SparkleIcon size={15} /></span>
              <span>
                <span className="auth-feature-title">Explicit Order Confirmation</span>
                Single-use previews with a second confirmation required for orders above ₹2,000.
              </span>
            </li>
          </ul>
        </aside>

        <section className="auth-card">
          <div className="auth-card-head">
            <h2>
              {tab === "eval"
                ? "Start a quick ordering session"
                : tab === "login"
                  ? "Welcome back"
                  : "Create your account"}
            </h2>
            <p>
              {tab === "eval"
                ? "Creates an isolated profile with your city, diet, and allergen rules."
                : tab === "login"
                  ? "Sign in to access your saved profile, live cart, and chat history."
                  : "Set up your delivery preferences and safety guardrails."}
            </p>
          </div>

          <div className="tabs" role="tablist" aria-label="Authentication mode">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "eval"}
              className={tab === "eval" ? "active" : ""}
              onClick={() => { setTab("eval"); setError(null); }}
            >
              Quick Profile
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "login"}
              className={tab === "login" ? "active" : ""}
              onClick={() => { setTab("login"); setError(null); }}
            >
              Sign In
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "register"}
              className={tab === "register" ? "active" : ""}
              onClick={() => { setTab("register"); setError(null); }}
            >
              Register
            </button>
          </div>

          <form onSubmit={handleSubmit} className="stack">
            {tab !== "eval" && (
              <>
                <label>
                  Email
                  <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" />
                </label>
                <label>
                  Password
                  <input type="password" required minLength={8} value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Minimum 8 characters" />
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
              <div className="alert error">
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
        </section>
      </div>
    </div>
  );
}
