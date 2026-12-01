import type { ReactElement, CSSProperties } from 'react';

export type IconName =
  | 'plus' | 'send' | 'help' | 'chev' | 'chevL' | 'chevR' | 'panel' | 'up' | 'down'
  | 'dot' | 'sun' | 'moon' | 'more' | 'min' | 'max' | 'sliders' | 'close'
  | 'briefcase' | 'list' | 'bolt' | 'star' | 'grid';

const paths: Record<IconName, ReactElement> = {
  plus: <><path d="M12 5v14M5 12h14" /></>,
  send: <><path d="M4 12l16-8-6 16-2-7-8-1z" /></>,
  help: <><circle cx="12" cy="12" r="9" /><path d="M9.5 9a2.5 2.5 0 015 0c0 1.5-2.5 2-2.5 4" /><path d="M12 17.5h.01" /></>,
  chev: <><path d="M6 9l6 6 6-6" /></>,
  chevL: <><path d="M15 6l-6 6 6 6" /></>,
  chevR: <><path d="M9 6l6 6-6 6" /></>,
  panel: <><rect x="3" y="3" width="18" height="18" rx="2" /><path d="M3 15h18" /></>,
  up: <><path d="M7 17l10-10M8 7h9v9" /></>,
  down: <><path d="M7 7l10 10M17 9v8h-8" /></>,
  dot: <><circle cx="12" cy="12" r="3" fill="currentColor" /></>,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" /></>,
  moon: <><path d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" /></>,
  more: <><circle cx="5" cy="12" r="1.3" fill="currentColor" /><circle cx="12" cy="12" r="1.3" fill="currentColor" /><circle cx="19" cy="12" r="1.3" fill="currentColor" /></>,
  min: <><path d="M5 12h14" /></>,
  max: <><path d="M4 8V4h4M20 8V4h-4M4 16v4h4M20 16v4h-4" /></>,
  sliders: <><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h14M18 18h2" /><circle cx="16" cy="6" r="2" /><circle cx="10" cy="12" r="2" /><circle cx="16" cy="18" r="2" /></>,
  close: <><path d="M6 6l12 12M18 6L6 18" /></>,
  briefcase: <><rect x="3" y="7" width="18" height="13" rx="2" /><path d="M8 7V5a2 2 0 012-2h4a2 2 0 012 2v2M3 13h18" /></>,
  list: <><path d="M8 6h13M8 12h13M8 18h13" /><circle cx="4" cy="6" r="1" fill="currentColor" /><circle cx="4" cy="12" r="1" fill="currentColor" /><circle cx="4" cy="18" r="1" fill="currentColor" /></>,
  bolt: <><path d="M13 2L4 14h7l-1 8 9-12h-7l1-8z" /></>,
  star: <><path d="M12 3l2.9 6 6.6.9-4.8 4.6 1.2 6.6L12 18l-5.9 3 1.2-6.6L2.5 9.9 9.1 9z" /></>,
  grid: <><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></>,
};

interface Props {
  name: string;
  size?: number;
  style?: CSSProperties;
}

export default function Icon({ name, size = 16, style }: Props) {
  const el = paths[name as IconName] || <circle cx="12" cy="12" r="5" />;
  return (
    <svg
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      viewBox="0 0 24 24"
      style={style}
    >
      {el}
    </svg>
  );
}
