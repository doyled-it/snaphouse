# Per-frame gallery (page half) plan

1. Tests first: `tests/js/frame-art-model.test.js` (effective settings, folder chips, write plan,
   labels, now line), plus the folder hash helpers in `gallery-viewer.test.js` and the `frames`
   parsing in `art-manager.test.js`. Keep the first failing run.
2. `rooms-model.js`: `parseArtControl` gains `frames`, `validateFolder` gains `frames`, no change for
   a document without them.
3. `frame-art-model.js` (pure): effective settings, chips, seed, write plan, labels, now line.
4. `gallery-viewer.js`: `#gallery/folder/<name>` helpers; a piece hash never reads as a folder.
5. `index.html`, `style.css`, `rooms.js`: Gallery home (frames now, folders with frame pills), folder
   view (back, title, rotating line, grid), the per-frame "<Frame> art" group on the Frame tab with
   one autosave queue per frame.
6. AGENTS.md (Gallery, Frame, Settings save themselves; panel stays as is), screenshots, full checks,
   PR.
