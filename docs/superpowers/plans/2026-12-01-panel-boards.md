# Panel boards subset

Stacked on the boards editor page (PR #232). Look approved in the frame boards mockup
(`panel-boards.html`, `?pinned=desk`): a Boards screen on the wall panel, reached from
More > Frames. Tap a board to select it, then Pin, Show now or Unpin. A tap alone never pins.

## Tasks

1. `panel-boards-model.js` (pure): `selectedBoard`, `boardsView` (visibility, rows, button
   states and labels, the status line), `panelSentLine`, `showNowText`, `showNowEnded`,
   `boardsRouteVisible`. Tests first in
   `tests/js/panel-boards-model.test.js`, against invented fixtures.
2. Routing in `panel-model.js`: `#frame/<id>/boards` is the screen `boards`; hidden falls back to
   `#frame`. The strip back button there returns to Frames (`backTarget`).
3. `panel-boards.js` (DOM): list with `board-preview.js` thumbnails, three buttons, status line.
   `panel-more.js` Frames screen gets a Boards button (only while boards are available).
   `panel.js` imports it; `rooms.js` only adds host hooks (`boardsInfo`, `showBoard`, `post`, `refreshControl`,
   `unpin`, `clock`, `now`). Show now uses `sendFrameCommand`, so `host.frameChange()` and the 90 s path apply.
4. `panel.css` rules under `html[data-panel]`: targets at least 76 px, text at least 20 px, the
   list scrolls inside for more than three boards, 800x480 without page scroll.
5. Tests: model, css, wiring (phone never loads the module). AGENTS.md Panel layout section.
6. Screenshots at 800x480, PR, CI.

The panel never edits boards, schedules, the gap or calendars.
