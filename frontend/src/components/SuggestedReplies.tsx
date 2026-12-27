import { useRef } from "react";
import type { SuggestedReply, SuggestionIcon } from "../utils/suggestedReplies";
import {
  CartIcon,
  CheckCircleIcon,
  ClockIcon,
  CompassIcon,
  LeafIcon,
  ReceiptIcon,
  SparkleIcon,
  UtensilsIcon,
} from "./Icons";

interface Props {
  suggestions: SuggestedReply[];
  disabled?: boolean;
  onSelect: (prompt: string) => void;
}

function renderIcon(icon: SuggestionIcon) {
  switch (icon) {
    case "clock":
      return <ClockIcon size={12} />;
    case "compass":
      return <CompassIcon size={12} />;
    case "utensils":
      return <UtensilsIcon size={12} />;
    case "cart":
      return <CartIcon size={12} />;
    case "receipt":
      return <ReceiptIcon size={12} />;
    case "leaf":
      return <LeafIcon size={12} />;
    case "check":
      return <CheckCircleIcon size={12} />;
    case "tag":
    case "sparkle":
    default:
      return <SparkleIcon size={12} />;
  }
}

export default function SuggestedReplies({ suggestions, disabled = false, onSelect }: Props) {
  const lockedRef = useRef(false);

  if (!suggestions || suggestions.length === 0) return null;

  function handleClick(prompt: string) {
    if (disabled || lockedRef.current) return;
    lockedRef.current = true;
    onSelect(prompt);
    window.setTimeout(() => {
      lockedRef.current = false;
    }, 350);
  }

  return (
    <div className="suggested-replies" role="group" aria-label="Suggested next messages">
      {suggestions.map((item) => (
        <button
          key={item.id}
          type="button"
          className="suggested-reply-chip"
          disabled={disabled}
          onClick={() => handleClick(item.prompt)}
          title={item.prompt}
        >
          <span className="suggested-reply-icon" aria-hidden="true">
            {renderIcon(item.icon)}
          </span>
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  );
}
