// Fetches the live board preview for the editor. No DOM beyond the injected `win` (blob URLs and
// AbortController) and no network except the injected `transport`:
//   transport(body, signal) -> Promise<{ status, header, blob }>
// It owns the debounce, one abortable request at a time, a sequence guard so an older answer never
// replaces a newer one, one blob URL at a time and the request timeout. `onState` receives
//   { phase: "loading", url? }
//   { phase: "ready", url, notes }
//   { phase: "stand-in", outcome: "tunnel" | "unavailable", label }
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

  function revoke() {
    if (url) win.URL.revokeObjectURL(url);
    url = null;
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
    onState(url ? { phase: "loading", url } : { phase: "loading" });
  }

  function standIn(outcome) {
    revoke();
    onState({ phase: "stand-in", outcome, label: standInLabel(outcome) });
  }

  async function attempt(mine, draft, body, tried) {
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
      onState({ phase: "ready", url, notes: slotNotes(result.header, draft) });
    } else if (outcome === "retry" && !tried) {
      loading();
      retry = timers.set(() => {
        retry = null;
        if (mine === seq && !stopped) attempt(mine, draft, body, true);
      }, RETRY_MS);
    } else {
      standIn(outcome === "tunnel" ? "tunnel" : "unavailable");
    }
  }

  function fire(draft) {
    debounce = null;
    if (stopped) return;
    cancelInFlight();
    const mine = ++seq;
    loading();
    attempt(mine, draft, liveBody(draft), false);
  }

  return {
    request(draft) {
      if (stopped) return;
      if (debounce !== null) timers.clear(debounce);
      debounce = timers.set(() => fire(draft), DEBOUNCE_MS);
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
