// Paper-trade variant of DockPortfolio shown when the top mode is
// 'trade'. Lists open paper F&O positions + paper equity holdings from
// the ITB backend (not Samco GraphQL). Reuses the same OpenPositionsPanel
// used at the top of the Paper Trade dashboard — close buttons per row
// place the opposite-side paper order.

import OpenPositionsPanel from '../paper-trade/OpenPositionsPanel';

export default function DockPaperPortfolio() {
  return <OpenPositionsPanel />;
}
