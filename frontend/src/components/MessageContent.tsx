import type { ReactNode } from "react";

interface Props {
  text: string;
}

/** Safe lightweight inline markdown renderer (never uses dangerouslySetInnerHTML). */
function renderInline(line: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\([DR]\d{3,4}\))/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let partIdx = 0;

  while ((match = pattern.exec(line)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(line.slice(lastIndex, match.index));
    }
    const token = match[0];
    const key = `${keyPrefix}-${partIdx++}`;
    if (token.startsWith("**") && token.endsWith("**")) {
      nodes.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("`") && token.endsWith("`")) {
      nodes.push(
        <code key={key} className="inline-code">
          {token.slice(1, -1)}
        </code>
      );
    } else {
      // Canonical dish/restaurant ID like (D0001) or (R001)
      nodes.push(
        <code key={key} className="id-chip">
          {token.slice(1, -1)}
        </code>
      );
    }
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < line.length) {
    nodes.push(line.slice(lastIndex));
  }
  return nodes;
}

function parseEntityCard(rawItem: string): {
  kind: "restaurant" | "dish";
  id: string;
  price?: string;
  eta?: string;
  status?: "open" | "closed";
  dietTags: string[];
} | null {
  const idMatch = /\(([DR]\d{3,4})\)/.exec(rawItem);
  if (!idMatch) return null;
  const id = idMatch[1];
  const kind = id.startsWith("R") ? "restaurant" : "dish";

  const priceMatch = /₹\s?[\d,]+/.exec(rawItem);
  const etaMatch = /\b(\d{1,3})\s*(?:min|mins|minutes)\b/i.exec(rawItem);
  const openMatch = /\b(open|available)\b/i.test(rawItem);
  const closedMatch = /\b(closed|unavailable)\b/i.test(rawItem);

  const dietTags: string[] = [];
  if (/\bjain\b/i.test(rawItem)) dietTags.push("Jain");
  if (/\bnon[-\s]?veg\b/i.test(rawItem)) dietTags.push("Non-Veg");
  else if (/\bveg(?:etarian)?\b/i.test(rawItem)) dietTags.push("Veg");
  if (/\begg(?:etarian)?\b/i.test(rawItem)) dietTags.push("Egg");

  return {
    kind,
    id,
    price: priceMatch ? priceMatch[0].replace(/\s+/g, "") : undefined,
    eta: etaMatch ? `${etaMatch[1]} min` : undefined,
    status: closedMatch ? "closed" : openMatch ? "open" : undefined,
    dietTags,
  };
}

export default function MessageContent({ text }: Props) {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let listItems: string[] = [];

  function flushList(idx: number) {
    if (listItems.length === 0) return;
    const hasEntityCards = listItems.some((item) => parseEntityCard(item) !== null);
    blocks.push(
      <ul key={`ul-${idx}`} className={hasEntityCards ? "dining-card-list" : "msg-list"}>
        {listItems.map((item, liIdx) => {
          const card = parseEntityCard(item);
          if (!card) {
            return <li key={`li-${idx}-${liIdx}`}>{renderInline(item, `li-${idx}-${liIdx}`)}</li>;
          }
          return (
            <li key={`li-${idx}-${liIdx}`} className={`dining-card ${card.kind}`}>
              <div className="dining-card-body">
                {renderInline(item, `li-${idx}-${liIdx}`)}
              </div>
              {(card.price || card.eta || card.status || card.dietTags.length > 0) && (
                <div className="dining-card-meta">
                  {card.dietTags.map((tag) => (
                    <span
                      key={tag}
                      className={`pill ${
                        tag === "Jain"
                          ? "diet-jain"
                          : tag === "Non-Veg"
                            ? "diet-nonveg"
                            : tag === "Egg"
                              ? "diet-egg"
                              : "diet-veg"
                      }`}
                    >
                      {tag}
                    </span>
                  ))}
                  {card.price && <span className="pill subtle dining-price">{card.price}</span>}
                  {card.eta && <span className="pill neutral">{card.eta}</span>}
                  {card.status && (
                    <span className={`pill ${card.status === "open" ? "open" : "closed"}`}>
                      {card.status === "open" ? "Open" : "Closed"}
                    </span>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    );
    listItems = [];
  }

  lines.forEach((rawLine, idx) => {
    const trimmed = rawLine.trim();
    const bulletMatch = /^[-*•]\s+(.*)$/.exec(trimmed);
    if (bulletMatch) {
      listItems.push(bulletMatch[1]);
      return;
    }

    flushList(idx);

    if (!trimmed) {
      if (blocks.length > 0) {
        blocks.push(<div key={`sp-${idx}`} className="msg-spacer" />);
      }
      return;
    }

    const headingMatch = /^#{1,4}\s+(.*)$/.exec(trimmed);
    if (headingMatch) {
      blocks.push(
        <div key={`h-${idx}`} className="msg-heading">
          {renderInline(headingMatch[1], `h-${idx}`)}
        </div>
      );
      return;
    }

    blocks.push(
      <p key={`p-${idx}`} className="msg-para">
        {renderInline(trimmed, `p-${idx}`)}
      </p>
    );
  });

  flushList(lines.length);
  return <div className="msg-content">{blocks}</div>;
}
