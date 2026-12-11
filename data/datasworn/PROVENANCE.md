# Datasworn source provenance

Extracted byte-for-byte from the user-supplied `datasworn-main.zip` (archive SHA-256 `18fa9f25baccad8a0c35bf7a0fed51504af69133481aac26717ff71a8c5508c9`). Source repository: https://github.com/rsek/datasworn (snapshot version 0.0.10; commit not established).

- `starforged.json`: original path `datasworn-main/datasworn/starforged/starforged.json`; SHA-256 `b42678352dbe0f547fa8b89d8978690db0efd2985594332b8334dde2614b5ce5`. Ironsworn: Starforged reference data by Shawn Tomkin; CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). See accompanying upstream package license for attribution. No modifications.
- `datasworn.schema.json`: original path `datasworn-main/datasworn/datasworn.schema.json`; SHA-256 `a62dff5c2bdc583d94166c716846c1f873db9f8243415539de723be00e8cbbd7`. Archive README and core package metadata identify schema as MIT. Full upstream MIT notice is not present in the provided archive; obtain and retain applicable notice before public redistribution. No modifications.
- `LICENSE-starforged.md`: original `datasworn-main/pkg/nodejs/@datasworn/starforged/LICENSE.md`.

No artwork or official rulebook PDF included. Schema validation passed locally with jsonschema Draft7Validator, but official rule fidelity still needs individual comparison. Snapshot may differ from the later official book.

## SF-002 verification

The supplied reference ZIP (distinct from the original archive listed above) has SHA-256 `fa42e9169beb31b44ab871f1aae3337002d539674c636f0498357e50f10b8178`. The two JSON files and the Starforged license match byte-for-byte at [upstream commit e4dbbd92](https://github.com/rsek/datasworn/tree/e4dbbd92283ed9c7fc37513295bfec62fe33ab4a). The Starforged license SHA-256 is `913bf6a42bd1da97a8aa041ad52e035826aa67d9de5a753e92643fe6c6371d17`.

The upstream README and published `@datasworn/core@0.0.10` metadata identify the schema as MIT. The release archive has the matching schema and no full MIT notice. The historical core license file examined was empty. Until the applicable notice is supplied, the public repository omits the schema. The Windows launcher, setup command and CI retrieve the exact schema from [the pinned upstream URL](https://raw.githubusercontent.com/rsek/datasworn/e4dbbd92283ed9c7fc37513295bfec62fe33ab4a/datasworn/datasworn.schema.json) into the ignored `data/datasworn/datasworn.schema.json` path. They verify and reuse the supplied or cached copy on subsequent runs, including offline. Runtime loading and validation are offline. Git does not track the local schema copy.

The December 2025 rulebook and January 2023 asset cards were unavailable during this import. See [Rules coverage](../../docs/RULES_COVERAGE.md) for pending verification.
