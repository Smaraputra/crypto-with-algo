---
paths:
  - "src/components/**"
  - "src/app/**"
  - "src/lib/access/**"
  - "src/lib/theme.ts"
  - "src/lib/chart-theme.ts"
---

# UI conventions and access tiers (CLAUDE.md Conventions, full text)

Moved line for line from the project `CLAUDE.md` on 2026-12-12 (seven Conventions bullets). It records closed or settled work. The current state of the project is the board, section 0 of `CLAUDE.md`.

- **CSS**: design tokens in `src/app/globals.css` (direction B "Tape"), light and dark with an in-house theme switch (`src/lib/theme.ts`, default follows the system). Components use tokens only, never hex values. Charts read colours through `useChartTheme()` (`src/lib/chart-theme.ts`).
- **Type**: Outfit for everything, numbers included, with `font-sans tabular-nums` for figures. No monospace face.
- **Colors**: brand green #00C57C (`--brand`) is the primary action fill only, with ink text on it. Green and red mean up and down only: light #067346 / #C21F36, dark #00C57C / #FF6B7A (`--up`, `--down`). Selected states (tabs, intervals, switches) use an ink fill (`bg-foreground text-background`), never green. `--accent` is the hover fill (panel-2), never a colour with meaning.
- **Missing values**: "n/a" in muted text, grey placeholder blocks while loading, never a fabricated zero, never a sign on zero.
- **Components**: shared primitives in `src/components/kit/` (PageHeader, Panel, StateNotice, SegmentedControl, EvidenceChip, PriceFigure, Tape, IdeaCells, RouteError); screens in `src/components/*-v2/` and the per-area folders. The shadcn primitives left in `src/components/ui/` are the Radix substrate, themed by the tokens.
- **Evidence wording**: the price score chip reads "No edge (measured)" everywhere. A signal surface carries one chip and at most one line; the full record lives on /research/record (the lab record page, formerly /lab).
- **Access tiers** (owner 2026-11-22, PR #218): high-value features (research, models and scores, heavy compute, the Journal) are admin-only; own-data tools (Portfolio, Alerts, Notes) and plain market data stay open to any signed-in user; marketing pages and `/api/public/*` stay public. The admin is the session whose email equals `ADMIN_EMAIL` (`requireAdmin()` is the only server check, `session.user.isAdmin` is a UI hint). The policy lives in `src/lib/access/policy.ts` (segment-boundary prefixes plus `OPEN_PAGE_EXCEPTIONS`). Every handler under an admin API prefix calls `adminApiGuard()` first, admin pages redirect non-admins to `/market`, and `route-coverage.test.ts` / `page-coverage.test.ts` fail when a new route or page under an admin prefix lacks its guard. A new feature must be placed in a tier when it is added.
