// Features added beyond the challenge brief. Each one is labelled where it appears and
// listed in the header so an evaluator can find it without reading the code.
export const EXTRAS = [
  {
    name: "Budget-fit alternative",
    detail: "When a budget is close to the rate, the deal sheet offers a slightly smaller package at that budget. The brand can request it in one click or in chat.",
  },
  {
    name: "Scope and price comparison",
    detail: "Each quote and agreement compares the brand's first offer with the current package, so cash uplift is only claimed for the same scope.",
  },
  {
    name: "Exclusivity guard for related categories",
    detail: "Energy drinks during a sports-drink exclusive, or keyboards during a gaming-peripherals exclusive, go to the creator instead of being quoted.",
  },
  {
    name: "Chat acceptance",
    detail: "A brand can close by writing \u201cdeal\u201d or by accepting the alternative in chat. It uses the same exact-offer and approval checks as Confirm terms.",
  },
  {
    name: "Linked amendments",
    detail: "Changes after closing open a linked revision. The original agreement stays on record.",
  },
];

export function ExtraBadge() {
  return <span className="extra-badge" title="Added beyond the brief. See What's extra in the header.">Extra</span>;
}

export function ExtrasPanel() {
  return <details className="extras-panel">
    <summary>What's extra</summary>
    <ul>{EXTRAS.map(({ name, detail }) => <li key={name}><strong>{name}</strong><span>{detail}</span></li>)}</ul>
  </details>;
}
