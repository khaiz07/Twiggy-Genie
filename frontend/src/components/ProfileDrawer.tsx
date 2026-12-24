import { useState, type FormEvent } from "react";
import { SUPPORTED_CITIES, api } from "../api/client";
import type { Diet, UserProfile } from "../types";
import { AlertTriangleIcon, CheckCircleIcon, CloseIcon, ShieldCheckIcon } from "./Icons";

interface Props {
  profile: UserProfile;
  onUpdated: (profile: UserProfile) => void;
  onClose: () => void;
}

const KNOWN_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

function formatAllergen(alg: string): string {
  return alg.replace(/_/g, " ");
}

export default function ProfileDrawer({ profile, onUpdated, onClose }: Props) {
  const [city, setCity] = useState(profile.city);
  const [address, setAddress] = useState(profile.address);
  const [diet, setDiet] = useState<Diet>(profile.diet);
  const [allergens, setAllergens] = useState<string[]>(profile.allergens);
  const [budget, setBudget] = useState<string>(profile.default_budget ? String(profile.default_budget) : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  }

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSavedMsg(null);
    try {
      const updated = await api.updateProfile({
        city,
        address: address.trim(),
        diet,
        allergens,
        default_budget: budget.trim() ? Number(budget) : null,
      });
      onUpdated(updated);
      setSavedMsg("Profile updated. Any pending order preview must be regenerated.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update profile.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="drawer-overlay" onClick={onClose} role="dialog" aria-modal="true" aria-label="Profile and Guardrails">
      <aside className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div>
            <h2>Profile &amp; Guardrails</h2>
            <span className="xs muted">Profile version v{profile.profile_version}</span>
          </div>
          <button type="button" className="btn-ghost btn-icon" onClick={onClose} aria-label="Close profile drawer">
            <CloseIcon size={16} />
          </button>
        </div>

        <div className="drawer-note">
          <ShieldCheckIcon size={16} />
          <span>
            Changes to diet, allergens, city, or address increment your profile version and automatically invalidate stale order confirmations.
          </span>
        </div>

        <form onSubmit={handleSave} className="stack">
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
            Delivery Address
            <input type="text" required value={address} onChange={(e) => setAddress(e.target.value)} />
          </label>

          <label>
            Default Budget (₹, soft warning)
            <input type="number" min={1} value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="Optional" />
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

          {error && (
            <div className="alert error">
              <AlertTriangleIcon size={15} />
              <span>{error}</span>
            </div>
          )}
          {savedMsg && (
            <div className="alert ok">
              <CheckCircleIcon size={15} />
              <span>{savedMsg}</span>
            </div>
          )}

          <button type="submit" className="btn-primary full" disabled={busy}>
            {busy ? "Saving..." : "Save Profile"}
          </button>
        </form>
      </aside>
    </div>
  );
}
