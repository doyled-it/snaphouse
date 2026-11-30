// The Litter tab and the Settings sign-in, drawn and wired. The rules are in
// litter-model.js; this module reads the parsed litter block rooms.js keeps, draws
// it into the static markup of index.html, runs the confirm-then-send flow for
// Clean now and Empty drawer reset, saves the robot settings through one autosave
// queue, and signs the account in and out. The wall panel reuses `view`,
// `sendCommand` and `edit` so it never has a second copy of any rule.
import { createAutosave, saveStatus } from "./autosave-queue.js";
import {
  SIGN_IN_NOTE,
  afterCommandPoll,
  changedCommands,
  checkSignIn,
  commandBody,
  commandOutcome,
  litterView,
  parseLitterText,
  settingsFromDoc,
  signInBody,
  signInOutcome,
  sparkline,
} from "./litter-model.js";

const SVG = "http://www.w3.org/2000/svg";

// The robot setting each settings key shows, for the optimistic overlay.
function overlay(doc, local) {
  if (!doc || !doc.robot || local.size === 0) return doc;
  const r = doc.robot;
  const get = (key, base) => (local.has(key) ? local.get(key).value : base);
  return {
    ...doc,
    robot: {
      ...r,
      nightMode: get("night_light_mode", r.nightMode),
      nightBrightness: get("night_light_brightness", r.nightBrightness),
      panelLock: get("panel_lock", r.panelLock),
      waitMinutes: get("wait_time", r.waitMinutes),
      volume: get("volume", r.volume),
      sleep: { ...r.sleep, on: get("sleep_mode", r.sleep.on) },
    },
  };
}

export function createLitterCard(deps) {
  const doc = deps.document;
  const $ = (id) => doc.getElementById(id);
  const q = {
    panel: $("lt-panel"),
    head: $("lt-head"),
    word: $("lt-word"),
    dot: $("lt-dot"),
    online: $("lt-online"),
    lastSeen: $("lt-lastseen"),
    signedOut: $("lt-signedout"),
    outWord: doc.querySelector(".lt-out-word"),
    line: $("lt-line"),
    gauges: $("lt-gauges"),
    drawerPct: $("lt-drawer-pct"),
    drawerBar: $("lt-drawer-bar"),
    drawerFill: $("lt-drawer-fill"),
    litterPct: $("lt-litter-pct"),
    litterFill: $("lt-litter-fill"),
    facts: $("lt-facts"),
    buttons: $("lt-buttons"),
    clean: $("lt-clean"),
    reset: $("lt-reset"),
    confirm: $("lt-confirm"),
    confirmText: $("lt-confirm-text"),
    confirmGo: $("lt-confirm-go"),
    confirmCancel: $("lt-confirm-cancel"),
    sent: $("lt-sent"),
    error: $("lt-error"),
    note: $("lt-note"),
    controls: $("lt-controls"),
    night: $("lt-night"),
    bright: $("lt-bright"),
    brightValue: $("lt-bright-v"),
    lock: $("lt-lock"),
    sleep: $("lt-sleep"),
    sleepWindow: $("lt-sleep-window"),
    wait: $("lt-wait"),
    volume: $("lt-volume"),
    volumeValue: $("lt-volume-v"),
    controlsError: $("lt-controls-error"),
    catsPanel: $("lt-cats-panel"),
    cats: $("lt-cats"),
    catsEmpty: $("lt-cats-empty"),
    recentPanel: $("lt-recent-panel"),
    recent: $("lt-recent"),
    recentEmpty: $("lt-recent-empty"),
    signin: $("litter-signin"),
    signinState: $("lts-state"),
    form: $("lts-form"),
    email: $("lts-email"),
    password: $("lts-password"),
    go: $("lts-go"),
    out: $("lts-out"),
    signout: $("lts-signout"),
    note2: $("lts-note"),
    signinError: $("lts-error"),
    signinOk: $("lts-ok"),
  };

  const afterCommand = afterCommandPoll();
  // Settings the owner changed that the hub has not shown back yet: key -> { value,
  // until }. `until` is Infinity while the write is unsent or in flight, and 25 s
  // after it was accepted; a poll that shows the value, or the deadline, ends it.
  const local = new Map();
  let written = {};
  let pending = null; // { action } while the second tap is awaited
  let busy = false;
  let poll = null;
  let refused = false;
  // What the owner asked for and has not been sent yet, per key. A write sends exactly
  // these, so a key already sent (and 504'd, refused or accepted) is never sent twice
  // just because the queue's merged object still carries it.
  const intent = new Map();
  let pendingShown = false; // the 504 sentence is on screen under Robot settings

  const queue = createAutosave({
    write: writeSettings,
    onState: (next) => {
      if (next === "saved" && refused) {
        refused = false;
        showStatus("idle");
        return;
      }
      showStatus(next);
    },
  });

  function showStatus(next) {
    const el = doc.querySelector('[data-status="litter"]');
    if (!el) return;
    const info = saveStatus(next);
    el.replaceChildren();
    el.classList.toggle("failed", info.retry);
    if (info.text) el.append(doc.createTextNode(info.text));
    if (info.retry) {
      const button = doc.createElement("button");
      button.type = "button";
      button.className = "save-retry";
      button.textContent = "Retry";
      button.addEventListener("click", () => queue.retry());
      el.append(button);
    }
  }

  function show(node, text) {
    node.hidden = !text;
    node.textContent = text || "";
  }

  // The document with the owner's unconfirmed changes on top.
  function effective() {
    const now = deps.now();
    const current = deps.getDoc();
    const base = settingsFromDoc(current);
    for (const [key, entry] of local) {
      if (entry.until <= now || base[key] === entry.value) local.delete(key);
    }
    if (pendingShown && ![...local.values()].some((entry) => entry.pend)) {
      pendingShown = false;
      show(q.controlsError, "");
    }
    return overlay(current, local);
  }

  function view() {
    const d = effective();
    return d ? litterView(d, deps.now(), deps.formatTime) : null;
  }

  // ---- Drawing -------------------------------------------------------------- //

  function drawSpark(values) {
    const svg = doc.createElementNS(SVG, "svg");
    svg.setAttribute("class", "lt-spark");
    svg.setAttribute("viewBox", "0 0 96 26");
    svg.setAttribute("width", "96");
    svg.setAttribute("height", "26");
    svg.setAttribute("aria-hidden", "true");
    const line = doc.createElementNS(SVG, "polyline");
    line.setAttribute("points", sparkline(values, 96, 26));
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "currentColor");
    line.setAttribute("stroke-width", "2");
    line.setAttribute("stroke-linecap", "round");
    line.setAttribute("stroke-linejoin", "round");
    svg.append(line);
    return svg;
  }

  let catsKey = "";
  function drawCats(cats) {
    const key = JSON.stringify(cats);
    if (key !== catsKey) {
      catsKey = key;
      q.cats.replaceChildren(
        ...cats.map((cat) => {
          const li = doc.createElement("li");
          const who = doc.createElement("div");
          const name = doc.createElement("b");
          name.className = "lt-name";
          name.textContent = cat.name;
          const visit = doc.createElement("span");
          visit.className = "ga-duration";
          visit.textContent = cat.lastVisit;
          who.append(name, visit);
          const weight = doc.createElement("div");
          weight.className = "lt-w";
          const num = doc.createElement("b");
          num.textContent = cat.weight === null ? "--" : cat.weight;
          weight.append(num, doc.createTextNode(cat.weight === null ? "" : " lb"));
          if (cat.trend) {
            const trend = doc.createElement("span");
            trend.className = "lt-trend";
            trend.append(drawSpark(cat.trend));
            weight.append(trend);
          }
          li.append(who, weight);
          return li;
        }),
      );
    }
    q.catsEmpty.hidden = cats.length > 0;
  }

  let recentKey = "";
  function drawRecent(lines) {
    const key = lines.join("\n");
    if (key !== recentKey) {
      recentKey = key;
      q.recent.replaceChildren(
        ...lines.map((text) => {
          const li = doc.createElement("li");
          li.textContent = text;
          return li;
        }),
      );
    }
    q.recentEmpty.hidden = lines.length > 0;
  }

  function setSwitch(button, on) {
    button.setAttribute("aria-checked", on ? "true" : "false");
    button.textContent = on ? "On" : "Off";
  }

  function setChips(group, value, disabled) {
    for (const chip of group.querySelectorAll(".chip")) {
      chip.classList.toggle("on", chip.dataset.value === String(value));
      chip.setAttribute("aria-pressed", chip.dataset.value === String(value) ? "true" : "false");
      chip.disabled = disabled;
    }
  }

  // A range follows the document unless a finger is dragging it right now.
  const dragging = new Set();

  function setRange(input, label, value, disabled) {
    if (!dragging.has(input)) input.value = value === null ? "0" : String(value);
    input.disabled = disabled || value === null;
    label.textContent = value === null ? "n/a" : `${dragging.has(input) ? input.value : value}%`;
  }

  function render() {
    const current = deps.getDoc();
    q.signin.hidden = !current;
    renderSignin(current);
    const v = view();
    if (!v) return;
    const ready = v.mode === "ready";
    q.signedOut.hidden = ready;
    for (const node of [q.head, q.gauges, q.note]) node.hidden = !ready;
    if (!ready) {
      for (const node of [q.facts, q.buttons, q.confirm, q.sent, q.error]) node.hidden = true;
    }
    q.controls.hidden = !ready;
    q.catsPanel.hidden = !ready;
    q.recentPanel.hidden = !ready;
    if (!ready) {
      q.outWord.textContent = v.mode === "signedout" ? "Not signed in" : "No litter box";
      q.line.textContent = v.line;
      q.signedOut.querySelector("a").hidden = v.mode !== "signedout";
      q.panel.dataset.state = v.mode;
      q.lastSeen.hidden = true;
      return;
    }
    const off = !v.controlsEnabled;
    q.panel.dataset.state = v.state;
    q.word.textContent = v.word;
    q.word.className = `ga-word lt-word ${v.tone}`;
    q.dot.className = `lt-dot${v.online ? " on" : ""}`;
    q.online.textContent = v.online ? "online" : "offline";
    show(q.lastSeen, v.lastSeen ? `${v.lastSeen}. Controls are off until it is back.` : "");
    q.drawerPct.textContent = v.drawer.pct === null ? "--" : `${v.drawer.pct}%`;
    q.drawerFill.style.width = `${v.drawer.pct || 0}%`;
    q.drawerBar.classList.toggle("warn", v.drawer.warn);
    q.litterPct.textContent = v.litter.pct === null ? "--" : `${v.litter.pct}%`;
    q.litterFill.style.width = `${v.litter.pct || 0}%`;
    q.facts.textContent = v.facts;
    q.facts.hidden = v.facts === "";
    const confirming = pending !== null;
    q.buttons.hidden = confirming;
    q.clean.disabled = v.clean.disabled || busy;
    q.reset.disabled = v.reset.disabled || busy;
    q.confirm.hidden = !confirming;
    setChips(q.night, v.nightMode, off);
    setRange(q.bright, q.brightValue, v.brightness, off);
    setSwitch(q.lock, v.panelLock);
    q.lock.disabled = off;
    setSwitch(q.sleep, v.sleep.on);
    q.sleep.disabled = v.sleep.disabled;
    q.sleepWindow.textContent = v.sleep.text;
    q.sleepWindow.hidden = v.sleep.text === "";
    setChips(q.wait, v.waitMinutes, off);
    setRange(q.volume, q.volumeValue, v.volume, off);
    drawCats(v.cats);
    drawRecent(v.recent);
  }

  function renderSignin(current) {
    if (!current) return;
    q.form.hidden = current.signedIn;
    q.out.hidden = !current.signedIn;
    q.signinState.textContent = current.signedIn
      ? "Signed in."
      : "Not signed in. Enter the Whisker account to see the litter box.";
    q.note2.textContent = SIGN_IN_NOTE;
  }

  // ---- Clean now and Empty drawer reset: ask once more, then send once ------ //

  function onDoc(next) {
    written = settingsFromDoc(next);
    // A change the hub accepted but has not shown back yet still counts as written, so
    // the next edit does not send it again.
    // A 504'd change is not claimed as written, and an expired hold counts for nothing.
    const now = deps.now();
    for (const [key, entry] of local) {
      if (entry.until !== Infinity && entry.until > now && !entry.pend) written[key] = entry.value;
    }
    queue.seed(written);
    render();
  }

  function endPoll() {
    if (poll !== null) {
      deps.clearInterval(poll);
      poll = null;
    }
    show(q.sent, "");
  }

  // After a command the page reads the document every 2 s for up to 25 s, or until
  // the robot's part of it changes.
  function startPoll(text) {
    endPoll();
    const started = deps.now();
    const before = JSON.stringify((deps.getDoc() || {}).robot || null);
    show(q.sent, text);
    poll = deps.setInterval(async () => {
      await deps.refresh();
      const changed = JSON.stringify((deps.getDoc() || {}).robot || null) !== before;
      if (changed || deps.now() - started >= afterCommand.forMs) endPoll();
    }, afterCommand.everyMs);
  }

  function takeReply(reply) {
    const next = reply.status === 200 ? parseLitterText(JSON.stringify(reply.body)) : null;
    if (next) deps.applyDoc(next);
  }

  // One POST litter/command. Never retried. Returns the outcome so the wall panel
  // can show the sentence too.
  async function sendCommand(action, value) {
    const body = commandBody(action, value);
    if (!body) return { kind: "error", text: "That can't be sent." };
    let outcome;
    try {
      const reply = await deps.post("/api/homebody/litter/command", body);
      outcome = commandOutcome(reply.status, reply.body);
      if (outcome.kind === "applied") takeReply(reply);
    } catch {
      outcome = { kind: "error", text: "Can't reach the house right now. Try again.", revert: true };
    }
    if (outcome.kind === "signin") deps.refresh();
    return outcome;
  }

  async function runAction(action) {
    if (busy) return;
    busy = true;
    pending = null;
    show(q.error, "");
    render();
    const outcome = await sendCommand(action);
    busy = false;
    if (outcome.kind === "applied") {
      startPoll("Sent. Waiting for the litter box.");
    } else if (outcome.kind === "pending") {
      startPoll(outcome.text);
    } else {
      show(q.error, outcome.text);
    }
    render();
  }

  const CONFIRMS = {
    clean: { text: "Start a clean cycle?", go: "Start" },
    reset_drawer: { text: "Reset the drawer gauge?", go: "Reset" },
  };

  function ask(action) {
    if (busy) return;
    show(q.error, "");
    show(q.sent, "");
    pending = { action };
    q.confirmText.textContent = CONFIRMS[action].text;
    q.confirmGo.textContent = CONFIRMS[action].go;
    render();
    q.confirmGo.focus();
  }

  // ---- Robot settings: send on change through one autosave queue ------------ //

  async function writeSettings() {
    // Send exactly what was asked since the last write, once each, in a fixed order.
    const batch = new Map(intent);
    const commands = changedCommands(written, Object.fromEntries(batch));
    for (const key of batch.keys()) {
      if (intent.get(key) === batch.get(key)) intent.delete(key);
    }
    // A tap with nothing to send (the hub already has the value) still gets an end: its
    // hold is finite, so it never outlives this write.
    const sending = new Set(commands.map((c) => c.action));
    for (const [key, value] of batch) {
      const entry = local.get(key);
      if (!sending.has(key) && entry && entry.until === Infinity && entry.value === value) {
        local.set(key, { value, until: deps.now() + afterCommand.forMs, pend: false });
      }
    }
    for (const [index, body] of commands.entries()) {
      const key = body.action;
      const outcome = await sendCommand(key, body.value);
      if (outcome.kind === "applied" || outcome.kind === "pending") {
        const pend = outcome.kind === "pending";
        if (!pend) written = { ...written, [key]: body.value };
        local.set(key, { value: body.value, until: deps.now() + afterCommand.forMs, pend });
        if (pend) {
          pendingShown = true;
          show(q.controlsError, outcome.text);
        }
        continue;
      }
      // A refusal puts this control, and the ones this write never got to send, back to
      // what the hub holds and says why. Other held changes stay as they are.
      for (const dropped of commands.slice(index)) {
        // A newer edit of the same key, still to be sent, keeps its overlay.
        if (!intent.has(dropped.action)) local.delete(dropped.action);
      }
      pendingShown = false;
      refused = true;
      show(q.controlsError, outcome.text);
      render();
      return;
    }
    startPoll("");
  }

  function edit(patch, options) {
    const sameKey = Object.keys(patch).some((key) => local.get(key)?.pend);
    for (const [key, value] of Object.entries(patch)) {
      local.set(key, { value, until: Infinity });
      intent.set(key, value);
    }
    // The sentence about a 504'd change stays while that change is held, unless this edit
    // is for the same key (it is sent again and the sentence comes back with the answer).
    if (!pendingShown || sameKey) {
      pendingShown = false;
      show(q.controlsError, "");
    }
    show(q.error, "");
    show(q.sent, "");
    render();
    queue.edit(patch, options);
  }

  // ---- Sign-in and sign-out -------------------------------------------------- //

  async function onSignIn(event) {
    event.preventDefault();
    const email = q.email.value;
    let password = q.password.value;
    show(q.signinError, "");
    show(q.signinOk, "");
    const problem = checkSignIn(email, password);
    if (problem) {
      password = "";
      show(q.signinError, problem);
      return;
    }
    q.go.disabled = true;
    let outcome;
    try {
      const reply = await deps.post("/api/homebody/litter/sign-in", signInBody(email, password));
      outcome = signInOutcome(reply.status, reply.body, password);
    } catch {
      outcome = { kind: "error", text: "Can't reach the house right now. Try again." };
    } finally {
      // Whatever the answer, neither field keeps what was typed.
      q.email.value = "";
      q.password.value = "";
      password = "";
      q.go.disabled = false;
    }
    if (outcome.kind === "ok") {
      show(q.signinOk, outcome.text);
      await deps.refresh();
    } else {
      show(q.signinError, outcome.text);
    }
  }

  async function onSignOut() {
    show(q.signinError, "");
    show(q.signinOk, "");
    q.signout.disabled = true;
    try {
      const reply = await deps.post("/api/homebody/litter/sign-out", {});
      if (reply.status === 200) {
        takeReply(reply);
        await deps.refresh();
      } else {
        show(q.signinError, signInOutcome(reply.status, reply.body).text);
      }
    } catch {
      show(q.signinError, "Can't reach the house right now. Try again.");
    } finally {
      q.signout.disabled = false;
    }
  }

  function wire() {
    q.clean.addEventListener("click", () => ask("clean"));
    q.reset.addEventListener("click", () => ask("reset_drawer"));
    q.confirmGo.addEventListener("click", () => {
      if (pending) runAction(pending.action);
    });
    q.confirmCancel.addEventListener("click", () => {
      pending = null;
      render();
    });
    for (const chip of q.night.querySelectorAll(".chip")) {
      chip.addEventListener("click", () => edit({ night_light_mode: chip.dataset.value }, { delayMs: 0 }));
    }
    for (const chip of q.wait.querySelectorAll(".chip")) {
      chip.addEventListener("click", () => edit({ wait_time: Number(chip.dataset.value) }, { delayMs: 0 }));
    }
    q.lock.addEventListener("click", () => {
      edit({ panel_lock: q.lock.getAttribute("aria-checked") !== "true" }, { delayMs: 0 });
    });
    q.sleep.addEventListener("click", () => {
      edit({ sleep_mode: q.sleep.getAttribute("aria-checked") !== "true" }, { delayMs: 0 });
    });
    for (const [input, key] of [[q.bright, "night_light_brightness"], [q.volume, "volume"]]) {
      input.addEventListener("pointerdown", () => dragging.add(input));
      for (const type of ["pointerup", "pointercancel"]) input.addEventListener(type, () => dragging.delete(input));
      input.addEventListener("input", () => edit({ [key]: Number(input.value) }));
      input.addEventListener("change", () => {
        dragging.delete(input);
        queue.flush();
      });
    }
    q.form.addEventListener("submit", onSignIn);
    q.signout.addEventListener("click", onSignOut);
  }

  return {
    wire,
    render,
    onDoc,
    view,
    sendCommand,
    run: runAction,
    edit,
    flush: () => queue.flush(),
    busy: () => busy,
    // What is on screen about the last command, and about the last settings change.
    notice: () => (q.error.hidden ? "" : q.error.textContent) || (q.sent.hidden ? "" : q.sent.textContent),
    settingsNotice: () => (q.controlsError.hidden ? "" : q.controlsError.textContent),
    startPoll,
  };
}
