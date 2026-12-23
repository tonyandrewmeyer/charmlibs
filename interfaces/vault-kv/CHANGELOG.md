# 1.0.1 - 23 December 2026

- Require `pydantic>=2.12`, the first release with wheels for every Python version this library supports (up to 3.14). `pydantic` 2.0 can't be installed on Python 3.12 or later.

# 1.0.0 - 26 November 2026

Migrate the Charmhub-hosted `charms.vault_k8s.v0.vault_kv` library (LIBAPI 0, LIBPATCH 16) to `charmlibs.interfaces.vault_kv`.

Changes from the Charmhub-hosted library:

- Drop the `pytest-interface-tester` dependency. Charms that only depended on it for this library can remove it.
- Remove `ProviderSchema` and `RequirerSchema`, which were not used by the library's public API. Use `VaultKvProviderSchema`, `AppVaultKvRequirerSchema` and `UnitVaultKvRequirerSchema` instead.
