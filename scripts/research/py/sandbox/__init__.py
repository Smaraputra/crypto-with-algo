"""Research sandbox. SANDBOX, exploration, no claim: nothing computed here validates a rule."""

# Owner, 2026-12-01: "Stop at 2026-10-31". Exclusive, and no flag overrides it: November 2026 onward is
# the forward sample on which a sandbox idea can later be checked. `scripts/ops/` pulls stop at the same date.
HISTORY_END = "2026-11-01T00:00:00Z"
HISTORY_END_MS = 1_793_491_200_000

# Owner, 2026-12-02: "Seal 2025-01 to 2026-10". Exclusive, and no flag, argument, environment variable or config key
# overrides it. The sandbox explores history that ends here. The span from here to `HISTORY_END` is the sealed span,
# on which a sandbox candidate is tested once by a separate package: nothing in `sandbox/` reads, counts the content of
# or summarises a row from it. `HISTORY_END` keeps its meaning as the end of what a pull may hold.
EXPLORE_END = "2025-01-01T00:00:00Z"
EXPLORE_END_MS = 1_735_689_600_000
