import { useState, type InputHTMLAttributes } from "react";
import { EyeIcon, EyeOffIcon } from "./Icons";

type PasswordInputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "type">;

/**
 * Accessible password input with an independent Show/Hide toggle button inside the field.
 * Always defaults to masked (`type="password"`) and never submits the enclosing form.
 */
export default function PasswordInput({ className, disabled, ...rest }: PasswordInputProps) {
  const [visible, setVisible] = useState(false);

  return (
    <span className="password-input-wrap">
      <input
        {...rest}
        disabled={disabled}
        type={visible ? "text" : "password"}
        className={className ? `password-input-field ${className}` : "password-input-field"}
      />
      <button
        type="button"
        className="password-toggle-btn"
        disabled={disabled}
        aria-label={visible ? "Hide password" : "Show password"}
        aria-pressed={visible}
        onClick={() => setVisible((prev) => !prev)}
      >
        {visible ? <EyeOffIcon size={16} /> : <EyeIcon size={16} />}
      </button>
    </span>
  );
}
