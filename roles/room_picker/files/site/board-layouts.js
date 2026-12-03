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
