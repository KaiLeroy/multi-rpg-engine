# Starforged rules coverage

**Imported** means the exact Datasworn record is available through the read-only index. **Reference-verified** requires comparison with the applicable official edition. **Implemented** requires executable mechanics and tests for the supported branches and their dependencies. SF-002 imports reference data and supports deterministic row lookup for four tables. SF-003 adds the ordinary action-roll calculation and match detection. SF-004 adds momentum meter arithmetic, negative-die cancellation and voluntary burn evaluation for ordinary action rolls. The full action-resolution lifecycle remains pending.

Page numbers below refer to printed pages. The central design chat verified ordinary action-roll calculation and matches against pp. 32–34 of the December 2025 official rulebook (PDF spreads 18–19, one-based), as recorded in [SF-003](tasks/SF-003.md). The central design chat also verified momentum (pp. 35–38), applicable impacts (pp. 50–52), and the Lose Momentum cost remainder (p. 199), as recorded in [SF-004](tasks/SF-004.md). The official PDFs were unavailable in this workspace. Verification for other entries remains pending.

| Rule or reference | Exact Datasworn ID or source location | Printed reference | Data | Official verification | Mechanics and dependencies to review |
|---|---|---|---|---|---|
| Face Danger | `starforged/moves/adventure/face_danger` | 147 | Imported | Pending | Not implemented. Check action roll outcomes and consequences. |
| Secure an Advantage | `starforged/moves/adventure/secure_an_advantage` | 148 | Imported | Pending | Not implemented. Check eligible stats and hit choices. |
| Gather Information | `starforged/moves/adventure/gather_information` | 149 | Imported | Pending | Not implemented. Check action roll outcomes and Pay the Price. |
| Ask the Oracle | `starforged/moves/fate/ask_the_oracle` | 229–231 | Imported | Pending | Not implemented. Check question types, odds and interpretation. |
| Pay the Price | `starforged/moves/fate/pay_the_price`, table `starforged/oracles/moves/pay_the_price` | 232 | Imported | Pending | Not implemented. Check consequence choices, table effects and follow-ups. |
| Tech ability 1 | `starforged/assets/path/tech/abilities/0` | Tech asset card (unpaginated), rulebook 54–59 for asset rules | Imported | Pending | Not implemented. Check applicability, weak-hit option and reroll timing. |
| Core Action, Theme, Descriptor, Focus | `starforged/oracles/core/action`, `starforged/oracles/core/theme`, `starforged/oracles/core/descriptor`, `starforged/oracles/core/focus` | 296–299 per the snapshot | Imported | Pending | Not implemented. Explicit roll values can be looked up without rolling or interpreting. |
| Ordinary action roll and matches | No standalone roll procedure ID in the snapshot. Stats are under `rules.stats`. | 32–34 | Stats imported | Verified by central design chat for basic calculation | Implemented in `starforged.rules.action_roll`. Tests cover the cap, ties, challenge comparisons, outcomes and match detection. |
| Full action-roll pipeline | Move and asset records vary. | 32–38 and applicable move or asset references | Reference records imported | Ordinary calculation and momentum verified. Exceptions pending. | Not implemented. Eligibility, authorization, rerolls, asset effects, consequences and durable choices remain separate. |
| Ordinary action-roll momentum and meter arithmetic | No standalone procedure ID in the snapshot. | 35–38, 50–52, 199 | Official rulebook procedure | Verified by central design chat within SF-004 scope | Implemented in `starforged.rules.momentum`. Callers provide applicable impact count. Unfulfilled loss is returned for later resolution. Full Lose Momentum, impact lifecycle, progress, asset exceptions and persistence remain pending. |
| Progress tracks and rolls | Legacy tracks are under `rules.special_tracks`. | 39–43, 44–46 | Tracks imported | Pending | Not implemented. Check progress scoring and available modifiers. |
| Meters and impacts | `rules.condition_meters`, `rules.impacts` | 47–53 | Imported | Impact effects on momentum verified | Full meter and impact lifecycle not implemented. Check condition meter limits and other impact interactions. |

Later coverage includes Check Your Gear (153), vow moves (156–160), legacy and experience (44–46, 224–225), Lose Momentum, Endure Harm, Endure Stress and Sacrifice Resources (199–205), Heal, Hearten, Resupply and Repair (210–214), and threshold moves (217–220). Verify exact IDs and reachable dependencies as their scope is established.

## Discrepancies and reconciliation

- The snapshot cites the May 2022 sources. The exact differences from the supplied later official editions remain unknown until those files are compared.
- The published core package's commit metadata points to `daf0aeec`. Its schema matches the pack, but its Starforged JSON differs. Both supplied JSON files match upstream commit `e4dbbd92`. The loader enforces the supplied hashes.
- The standard move list has 56 entries. The complete index has 68 typed moves because 12 live under asset abilities. Asset abilities, including Tech's first ability, have their own IDs and retain the source's zero-based suffixes. These classifications carry no execution semantics.
- Compare each candidate record against the exact official edition, recording page or card, wording or timing discrepancies, prerequisites, outcomes and required follow-ups. Record the official reconciliation before implementing a handler. Keep upstream reference bytes unchanged. If either source is missing or ambiguous, leave verification pending and record the unresolved question for design review.
