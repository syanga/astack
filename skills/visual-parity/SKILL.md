---
name: visual-parity
description: Verify pixel-exact visual parity. Use when a migration must preserve a component's appearance or the user asks to match a reference implementation exactly.
---

# Verify visual parity

1. Establish the baseline before migration. Capture every relevant component state with a repeatable screenshot test. When matching two implementations, capture the reference too. If the baseline looks wrong, stop and ask. Without a baseline, report parity as unverified.
2. Keep the baseline and test fixed. Use the same browser, viewport, scale, theme, fonts, and data for both captures. In T3 Code, follow [t3-preview](../t3-preview/SKILL.md) for `preview_*` checks. Use Playwright or headless Chrome for automated captures.
3. For a migration, finish shared components first. Then migrate one component at a time. For [parallel work](../principles/separate-before-serializing-shared-state.md), assign each component to one owner in a separate worktree. For verification alone, leave the implementation unchanged.
4. Diff each pair of images pixel by pixel. Any nonzero difference fails. Inspect the differing pixels. Unless the user asked only for verification, fix the rendering and repeat until every state has zero differing pixels. Never restructure a component just to pass the comparison.
5. When the user requests a PR, follow [open-pr](../open-pr/SKILL.md) for each component or independent batch that passes.

Report the components checked or migrated, the pixel counts by state, the baseline test location, and any work left.
