# Styling

## Design system

Tokens live in `src/styles/globals.css` under `:root` and `[data-theme="dark"]`.

| Token | Light | Dark | Role |
|---|---|---|---|
| `--paper` | off-white (`#fbf8f2`) | near-black | Page background. |
| `--ink` | near-black (`#14110d`) | off-white | Primary text. |
| `--mute` | mid-grey | mid-grey | Secondary text / borders. |
| `--accent` | set from `ACCENTS[accent]` | same | Focus, CTAs, up-market highlights. |
| `--up` / `--down` | green / red | green / red | Market direction. |
| `--radius` | 10px | — | Standard corner. |
| `--shadow` | subtle drop | subtle drop | Card elevation. |

### Typography

| Family | Use |
|---|---|
| `Fraunces` (serif) | Display headlines, persona hero headline italic em, `ArtHead .title`. |
| `Geist` (sans) | UI body, labels, tables. |
| `JetBrains Mono` | Numeric columns, ticker prices, strike tables, code blocks. |

## Theme toggle

`App.tsx` writes `<html data-theme="light|dark">` and mirrors to `localStorage.theme`. All dark-mode rules are `[data-theme="dark"] …` overrides of the same tokens — no `.dark` class is used.

## Accent colors

Five named accents. `App.tsx` maps name → hex and sets `--accent` on `<html>`:

| Name | Hex |
|---|---|
| `lime` | `#c6ff3a` (default) |
| `amber` | `#f5c518` |
| `violet` | `#a78bfa` |
| `sky` | `#60a5fa` |
| `ember` | `#d97757` |

`TweaksPanel` swatches set `accent` in `App` state; persisted in `localStorage.accent`.

## Layout (full viewport)

The app is full-viewport. `<html>`, `<body>`, and `#root` are all `height: 100%`, and `.app` uses CSS grid to consume that directly. No `transform: scale()`, no letterboxing, no fixed design canvas.

**Event handlers:** pointer coordinates (`e.clientY`, `getBoundingClientRect()`) are used as-is — no scale division. The dock resize effect in `App.tsx` is the reference pattern:

```ts
const app = document.querySelector('.app') as HTMLElement;
const rect = app.getBoundingClientRect();
const yFromBottom = rect.bottom - e.clientY;
setDockHeight(Math.max(140, Math.min(rect.height - 120, yFromBottom)));
```

**Historical note:** an earlier version of the app rendered inside a fixed 1440×900 `StageWrap` and scaled uniformly to fit the viewport. That is gone — do not reintroduce `.stage` / `.stage-inner` selectors or scale-division math. Responsive behaviour comes from the existing `@media (max-width: 900px)` rules in `globals.css`; extend those when tuning for narrow viewports.

## CSS scoping rule (critical)

**Every component-specific stylesheet MUST prefix every selector with the component's root class.**

Example — `src/components/auth/login.css`:

```css
.login-page .pc.up { color: var(--up); }
.login-page .tk .pc.up { color: var(--up); }
.login-page .ticker-track { animation: tape 40s linear infinite; }
```

Not:

```css
.pc.up { color: var(--up); }            /* WRONG — leaks globally */
.ticker-track { animation: tape ...; }   /* WRONG — redefines global class */
```

### The bug that motivated this

An earlier build shipped `login.css` with unscoped selectors. `.pc.up`, `.tk`, and `.ticker-track` from the login hero leaked into `TopBar.tsx`'s ticker tape, breaking the marquee animation and recoloring unrelated price cells. The fix was mechanical: prefix every rule (including keyframes inside the file where they clash) with `.login-page`, and move any truly global tokens into `globals.css`.

### Rule of thumb for new components

If you create a component-level stylesheet, the component's JSX root gets a unique root class (`login-page`, `tweaks-panel`, etc.) and **every** selector in the stylesheet starts with that class. If a style is shared across components, put it in `globals.css`, not in a component file.

Tailwind is not used. CSS-in-JS is not used. Everything is plain CSS with a token-driven palette.

## Keyframes

Declared once in `globals.css` for shared animations (`tape`, `fade-in`, `stream-in`, spinners). If a component file needs its own keyframe, scope the `@keyframes` name uniquely (e.g., `tape-login`) to avoid collision.
