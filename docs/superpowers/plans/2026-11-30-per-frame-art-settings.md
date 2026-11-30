# Per-frame art settings (hub half) plan

1. Tests first in `test_artlib.py` and `test_artadmin.py` (seed, shared write isolation, validation,
   Ente append, rename, delete, old state, index `folders[].frames`).
2. `artlib.py`: `frames` in state and normalisation, `set_frame_settings`, `frame` on `set_interval`
   and `set_folder_enabled`, Ente reconcile, rename, delete, index field.
3. `artadmin.py`: `frame` on `/api/art/settings` and `/api/art/folder/enable`.
4. Contract and AGENTS.md. Full checks, then the PR.
