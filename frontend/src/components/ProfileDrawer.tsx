import { useCallback, useEffect, useState, type FormEvent } from "react";
import { SUPPORTED_CITIES, api } from "../api/client";
import type { Diet, UserProfile } from "../types";
import {
  AlertTriangleIcon,
  CheckCircleIcon,
  CloseIcon,
  LockIcon,
  ShieldCheckIcon,
  UserIcon,
  UtensilsIcon,
} from "./Icons";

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
  const [fullName, setFullName] = useState(profile.full_name || "");
  const [city, setCity] = useState(profile.city);
  const [address, setAddress] = useState(profile.address);
  const [diet, setDiet] = useState<Diet>(profile.diet);
  const [allergens, setAllergens] = useState<string[]>(profile.allergens);
  const [budget, setBudget] = useState<string>(profile.default_budget ? String(profile.default_budget) : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);

  useEffect(() => {
    setFullName(profile.full_name || "");
    setCity(profile.city);
    setAddress(profile.address);
    setDiet(profile.diet);
    setAllergens(profile.allergens);
    setBudget(profile.default_budget ? String(profile.default_budget) : "");
  }, [profile]);

  const requestClose = useCallback(() => {
    if (closing) return;
    setClosing(true);
    window.setTimeout(() => {
      onClose();
    }, 220);
  }, [closing, onClose]);

  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        requestClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [requestClose]);

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  }

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    const cleanName = fullName.trim();
    if (!cleanName) {
      setError("Full Name cannot be empty.");
      return;
    }

    setBusy(true);
    setError(null);
    setSavedMsg(null);
    try {
      const updated = await api.updateProfile({
        full_name: cleanName,
        city,
        address: address.trim(),
        diet,
        allergens,
        default_budget: budget.trim() ? Number(budget) : null,
      });
      const versionChanged = updated.profile_version !== profile.profile_version;
      onUpdated(updated);
      setSavedMsg(
        versionChanged
          ? "Profile updated. Any pending order preview must be regenerated."
          : "Profile saved successfully."
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update profile.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className={`drawer-overlay ${closing ? "is-closing" : ""}`}
      onClick={requestClose}
      role="dialog"
      aria-modal="true"
      aria-label="Profile and Food Preferences"
    >
      <aside className={`drawer ${closing ? "is-closing" : ""}`} onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div>
            <h2>Profile &amp; Food Preferences</h2>
            <span className="xs muted">Profile version v{profile.profile_version}</span>
          </div>
          <button type="button" className="btn-ghost btn-icon" onClick={requestClose} aria-label="Close profile drawer">
            <CloseIcon size={16} />
          </button>
        </div>

        <form onSubmit={handleSave} className="stack">
          {/* Section 1: Personal Information */}
          <section className="profile-section" aria-labelledby="profile-personal-heading">
            <div className="profile-section-head">
              <span className="profile-section-icon" aria-hidden="true">
                <UserIcon size={14} />
              </span>
              <h3 id="profile-personal-heading">Personal Information</h3>
            </div>

            <div className="stack-sm">
              <label>
                Full Name
                <input
                  type="text"
                  required
                  maxLength={120}
                  autoComplete="name"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Enter your full name"
                />
              </label>

              <div className="readonly-field-group">
                <div className="readonly-field-label">
                  <span>Email Address</span>
                  {profile.email ? (
                    <span className="pill open readonly-badge">
                      <CheckCircleIcon size={11} />
                      Authenticated
                    </span>
                  ) : (
                    <span className="pill subtle readonly-badge">Quick Profile</span>
                  )}
                </div>
                <div
                  className="readonly-field-value"
                  aria-readonly="true"
                  title="Email address cannot be changed from this profile form"
                >
                  <LockIcon size={13} />
                  <span className={profile.email ? "mono small" : "small muted"}>
                    {profile.email || "No email linked to this Quick Profile session"}
                  </span>
                </div>
                <span className="xs muted">
                  Your authenticated account email is read-only and cannot be changed here.
                </span>
              </div>
            </div>
          </section>

          {/* Section 2: Food Preferences & Delivery */}
          <section className="profile-section" aria-labelledby="profile-food-heading">
            <div className="profile-section-head">
              <span className="profile-section-icon" aria-hidden="true">
                <UtensilsIcon size={14} />
              </span>
              <h3 id="profile-food-heading">Food Preferences &amp; Delivery</h3>
            </div>

            <div className="drawer-note">
              <ShieldCheckIcon size={15} />
              <span>
                Changes to diet, allergens, city, or address increment your profile version and automatically invalidate stale order confirmations.
              </span>
            </div>

            <div className="stack-sm">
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
                  Dietary Preference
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
                <input
                  type="text"
                  required
                  value={address}
                  onChange={(e) => setAddress(e.target.value)}
                />
              </label>

              <label>
                Default Budget (₹, soft warning)
                <input
                  type="number"
                  min={1}
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                  placeholder="Optional"
                />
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
            </div>
          </section>

          {error && (
            <div className="alert error" role="alert">
              <AlertTriangleIcon size={15} />
              <span>{error}</span>
            </div>
          )}
          {savedMsg && (
            <div className="alert ok" role="status" aria-live="polite">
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
