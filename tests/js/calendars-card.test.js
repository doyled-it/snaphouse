// The Calendars section under a fake DOM: an error stays until the owner acts again, the
// link never survives an add, and Enter works without a form.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createCalendarsCard } from "../../roles/room_picker/files/site/calendars-card.js";
import { everything } from "./fake-dom.js";
import { flush, pageDocument } from "./page-harness.js";

const CANARY = "canary-91b2e7";
const LINK = `https://calendar.google.com/calendar/ical/invented/private-${CANARY}/basic.ics`;
const LIST = [{ id: "cal-1", kind: "google", added: "2026-11-30", color: null, color_source: null, ok: true, last_ok: null }];

function setup({ addReply, feed } = {}) {
  const doc = pageDocument();
  const posts = [];
  const card = createCalendarsCard({
    document: doc,
    post: async (path, body) => {
      posts.push({ path, body });
      return addReply || { ok: true, data: LIST };
    },
    get: async (path) => {
      if (path === "/api/boards/feed/status") return feed || { status: 200, text: '{"configured": true, "last_post_age_s": 60}' };
      return { status: 200, text: JSON.stringify(LIST) };
    },
  });
  card.wire();
  return { doc, card, posts };
}

test("an error from the owner's last action stays through the minute's refresh, and goes at the next action", async () => {
  const { doc, card } = setup({ addReply: { ok: false, status: 409, error: "That calendar is already added." } });
  await card.refresh(true);
  doc.getElementById("cal-link").value = LINK;
  await doc.getElementById("cal-go").click();
  assert.equal(doc.getElementById("cal-error").textContent, "That calendar is already added.");
  await card.refresh(true);
  assert.equal(doc.getElementById("cal-error").textContent, "That calendar is already added.");
  assert.equal(doc.getElementById("cal-error").hidden, false);
  doc.getElementById("cal-link").value = "";
  await doc.getElementById("cal-go").click();
  assert.equal(doc.getElementById("cal-error").textContent, "Paste the calendar link first.");
});

test("the link is cleared whatever the answer and is nowhere on the page afterwards", async () => {
  for (const addReply of [{ ok: true, data: LIST }, { ok: false, status: 502, error: `Could not read ${LINK}` }, { ok: false, status: 409, error: "x" }]) {
    const { doc, card } = setup({ addReply });
    await card.refresh(true);
    doc.getElementById("cal-link").value = LINK;
    await doc.getElementById("cal-go").click();
    await flush();
    assert.equal(doc.getElementById("cal-link").value, "");
    assert.equal(everything(doc).includes(CANARY), false);
  }
});

test("Enter in the link field adds the calendar, without a form submit", async () => {
  const { doc, card, posts } = setup();
  await card.refresh(true);
  doc.getElementById("cal-link").value = LINK;
  await doc.getElementById("cal-link").dispatch("keydown", { key: "Enter" });
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/api/boards/calendars/add");
});

test("a refused feed status says the home Wi-Fi, not 'not set up'", async () => {
  const { doc, card } = setup({ feed: { status: 403, text: '{"error": "x"}' } });
  await card.refresh(true);
  assert.equal(doc.getElementById("fd-line").textContent, "Claude usage can only be checked from the home Wi-Fi.");
});

test("a missing feed route reads not set up", async () => {
  const { doc, card } = setup({ feed: { status: 404, text: "" } });
  await card.refresh(true);
  assert.equal(doc.getElementById("fd-line").textContent, "Claude usage: not set up.");
});
