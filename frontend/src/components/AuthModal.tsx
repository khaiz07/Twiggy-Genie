import { useState, type FormEvent } from "react";
import { SUPPORTED_CITIES, api, setStoredToken } from "../api/client";
import type { Diet, UserProfile } from "../types";

interface Props {
  onAuthenticated: (profile: UserProfile) => void;
}

const KNOWN_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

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
      <div className="auth-card">
        <div className="auth-brand">
          <span className="brand-dot" />
          <h1>Twiggy Genie</h1>
        </div>
        <p className="muted">
          AI food ordering powered by verified MCP tools, dietary &amp; allergen guardrails, and explicit order confirmation.
        </p>

        <div className="tabs">
          <button type="button" className={tab === "eval" ? "active" : ""} onClick={() => { setTab("eval"); setError(null); }}>
            Quick Profile
          </button>
          <button type="button" className={tab === "login" ? "active" : ""} onClick={() => { setTab("login"); setError(null); }}>
            Sign In
          </button>
          <button type="button" className={tab === "register" ? "active" : ""} onClick={() => { setTab("register"); setError(null); }}>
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
                <legend>Allergens to strictly block</legend>
                <div className="chip-grid">
                  {KNOWN_ALLERGENS.map((alg) => (
                    <button
                      key={alg}
                      type="button"
                      className={allergens.includes(alg) ? "chip selected" : "chip"}
                      onClick={() => toggleAllergen(alg)}
                    >
                      {alg.replace("_", " ")}
                    </button>
                  ))}
                </div>
              </fieldset>
            </>
          )}

          {error && <div className="alert error">{error}</div>}

          <button type="submit" className="btn-primary" disabled={busy}>
            {busy ? "Connecting..." : tab === "eval" ? "Start Ordering Session" : tab === "login" ? "Sign In" : "Create Account"}
          </button>
        </form>
      </div>
    </div>
  );
}
