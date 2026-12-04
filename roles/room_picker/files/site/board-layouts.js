// Slot rectangles for the five board layouts on the frame's 800 by 480 stage, in
// slot order. Copied from the approved mockup (render_boards.py geometry) and the
// frame renderer; board-layouts.test.js pins the sizes to boardspec-table.json.
export const STAGE = { w: 800, h: 480 };

export const LAYOUT_RECTS = {
  "focus": [
    { size: "large", x: 12, y: 12, w: 776, h: 300 },
    { size: "small", x: 12, y: 324, w: 185, h: 144 },
    { size: "small", x: 209, y: 324, w: 185, h: 144 },
    { size: "small", x: 406, y: 324, w: 185, h: 144 },
    { size: "small", x: 603, y: 324, w: 185, h: 144 },
  ],
  "one-big-four": [
    { size: "large", x: 12, y: 12, w: 456, h: 456 },
    { size: "small", x: 480, y: 12, w: 308, h: 105 },
    { size: "small", x: 480, y: 129, w: 308, h: 105 },
    { size: "small", x: 480, y: 246, w: 308, h: 105 },
    { size: "small", x: 480, y: 363, w: 308, h: 105 },
  ],
  "six": [
    { size: "small", x: 12, y: 12, w: 250, h: 222 },
    { size: "small", x: 274, y: 12, w: 250, h: 222 },
    { size: "small", x: 536, y: 12, w: 250, h: 222 },
    { size: "small", x: 12, y: 246, w: 250, h: 222 },
    { size: "small", x: 274, y: 246, w: 250, h: 222 },
    { size: "small", x: 536, y: 246, w: 250, h: 222 },
  ],
  "two-wide-four": [
    { size: "wide", x: 12, y: 12, w: 776, h: 150 },
    { size: "wide", x: 12, y: 174, w: 776, h: 150 },
    { size: "small", x: 12, y: 336, w: 185, h: 132 },
    { size: "small", x: 209, y: 336, w: 185, h: 132 },
    { size: "small", x: 406, y: 336, w: 185, h: 132 },
    { size: "small", x: 603, y: 336, w: 185, h: 132 },
  ],
  "dense": [
    { size: "large", x: 12, y: 12, w: 352, h: 456 },
    { size: "small", x: 376, y: 12, w: 200, h: 144 },
    { size: "small", x: 588, y: 12, w: 200, h: 144 },
    { size: "small", x: 376, y: 168, w: 200, h: 144 },
    { size: "small", x: 588, y: 168, w: 200, h: 144 },
    { size: "small", x: 376, y: 324, w: 200, h: 144 },
    { size: "small", x: 588, y: 324, w: 200, h: 144 },
  ],
};

// A slot's rectangle in percent of the stage, for an outline laid over the live picture.
export function slotOutline(layout, index) {
  const r = (LAYOUT_RECTS[layout] || [])[index];
  if (!r) return null;
  return {
    left: (r.x / STAGE.w) * 100,
    top: (r.y / STAGE.h) * 100,
    width: (r.w / STAGE.w) * 100,
    height: (r.h / STAGE.h) * 100,
  };
}

// The slot under a point given as fractions (0 to 1) of the picture, or null in a gap or margin.
export function slotAt(layout, fx, fy) {
  const x = fx * STAGE.w;
  const y = fy * STAGE.h;
  const rects = LAYOUT_RECTS[layout] || [];
  for (let i = 0; i < rects.length; i += 1) {
    const r = rects[i];
    if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) return i;
  }
  return null;
}
