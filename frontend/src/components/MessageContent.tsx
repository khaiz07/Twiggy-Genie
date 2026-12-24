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

export default function MessageContent({ text }: Props) {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let listItems: string[] = [];

  function flushList(idx: number) {
    if (listItems.length === 0) return;
    blocks.push(
      <ul key={`ul-${idx}`} className="msg-list">
        {listItems.map((item, liIdx) => (
          <li key={`li-${idx}-${liIdx}`}>{renderInline(item, `li-${idx}-${liIdx}`)}</li>
        ))}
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
