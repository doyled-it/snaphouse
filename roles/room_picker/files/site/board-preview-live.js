// Fetches the live board preview for the editor. No DOM beyond the injected `win` (blob URLs and
// AbortController) and no network except the injected `transport`:
//   transport(body, signal) -> Promise<{ status, header, blob }>
// It owns the debounce, one abortable request at a time, a sequence guard so an older answer never
// replaces a newer one, one blob URL at a time and the request timeout. `onState` receives
//   { phase: "loading", url?, snapshot?, notes? }   snapshot: the draft the picture on screen was drawn from
//   { phase: "ready", url, notes, snapshot }
//   { phase: "stand-in", outcome: "tunnel" | "invalid" | "unavailable", label }
// The snapshot is a deep copy ({ layout, slots }) taken when the request fires, so an edit made in
// place afterwards never changes what the picture on screen is said to show.
import { DEBOUNCE_MS, TIMEOUT_MS, liveBody, outcomeOf, slotNotes, standInLabel } from "./board-preview-live-model.js";

const RETRY_MS = 1000;

export function createLivePreview({ doc, win, transport, now, timers, onState }) {
  const Abort = win.AbortController || AbortController;
  let seq = 0;
  let stopped = false;
  let controller = null;
  let debounce = null;
  let retry = null;
  let timeout = null;
  let url = null;
  let shown = null;
  let shownNotes = [];

  function revoke() {
    if (url) win.URL.revokeObjectURL(url);
    url = null;
    shown = null;
    shownNotes = [];
  }

  function clearTimers() {
    if (debounce !== null) timers.clear(debounce);
    if (retry !== null) timers.clear(retry);
    if (timeout !== null) timers.clear(timeout);
    debounce = retry = timeout = null;
  }

  function cancelInFlight() {
    if (controller) controller.abort();
    controller = null;
    if (timeout !== null) timers.clear(timeout);
    timeout = null;
    if (retry !== null) timers.clear(retry);
    retry = null;
  }

  function loading() {
    onState(url ? { phase: "loading", url, snapshot: shown, notes: shownNotes } : { phase: "loading" });
  }

  function standIn(outcome, error) {
    revoke();
    onState({ phase: "stand-in", outcome, label: standInLabel(outcome, error) });
  }

  async function attempt(mine, snap, body, tried) {
    const ctl = new Abort();
    controller = ctl;
    let timedOut = false;
    timeout = timers.set(() => {
      timedOut = true;
      ctl.abort();
    }, TIMEOUT_MS);
    let result;
    try {
      result = await transport(body, ctl.signal);
    } catch {
      result = { status: timedOut ? "timeout" : "network" };
    }
    if (mine !== seq || stopped) return;
    if (timeout !== null) timers.clear(timeout);
    timeout = null;
    controller = null;
    const outcome = outcomeOf(result.status);
    if (outcome === "live" && result.blob) {
      const next = win.URL.createObjectURL(result.blob);
      revoke();
      url = next;
      shown = snap;
      shownNotes = slotNotes(result.header, snap);
      onState({ phase: "ready", url, notes: shownNotes, snapshot: snap });
    } else if (outcome === "retry" && !tried) {
      loading();
      retry = timers.set(() => {
        retry = null;
        if (mine === seq && !stopped) attempt(mine, snap, body, true);
      }, RETRY_MS);
    } else {
      standIn(outcome === "retry" || outcome === "live" ? "unavailable" : outcome, result.error);
    }
  }

  function fire(draft) {
    debounce = null;
    if (stopped) return;
    cancelInFlight();
    const mine = ++seq;
    const body = liveBody(draft);
    const snap = JSON.parse(JSON.stringify(body));
    loading();
    attempt(mine, snap, body, false);
  }

  return {
    request(draft) {
      if (stopped) return;
      seq += 1; // an answer for an older edit that lands before the debounce ends is dropped
      if (debounce !== null) timers.clear(debounce);
      debounce = timers.set(() => fire(draft), DEBOUNCE_MS);
    },
    // The draft cannot be drawn: stand in with this sentence and send nothing.
    reject(sentence) {
      if (stopped) return;
      seq += 1;
      if (debounce !== null) timers.clear(debounce);
      debounce = null;
      cancelInFlight();
      standIn("invalid", sentence);
    },
    // The picture on screen would not decode: stand in and ignore any answer still in flight.
    broken() {
      if (stopped) return;
      seq += 1;
      if (debounce !== null) timers.clear(debounce);
      debounce = null;
      cancelInFlight();
      standIn("unavailable");
    },
    stop() {
      stopped = true;
      seq += 1;
      clearTimers();
      if (controller) controller.abort();
      controller = null;
      revoke();
    },
  };
}
