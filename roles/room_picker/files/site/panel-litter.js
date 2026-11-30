// The panel's Litter screens: the box now (left) with Clean now and Empty reset on
// two taps, the cats and recent (right), and the robot settings on a second screen.
// Rules are in panel-litter-model.js; this file only draws and wires. There is no
// sign-in here (no keyboard): a signed-out box says to use the phone.
import { button, el, icon, setText } from "./panel-dom.js";
import { ARM_MS, litterArm, mainView, settingsView, stepPercent } from "./panel-litter-model.js";

// A row of chips built once. `set` only changes data-on and disabled on the buttons it
// has, so the panel's 500 ms redraw never replaces a button between a finger going down
// and coming up (which would drop the tap). The list is rebuilt only if its length changes.
export function chipRow(onPick) {
  const row = el("div", "p-litter-seg");
  return {
    row,
    set(chips, disabled) {
      if (row.children.length !== chips.length) {
        row.replaceChildren(...chips.map((c) => button("p-litter-chip", c.label, () => onPick(c.value))));
      }
      chips.forEach((c, i) => {
        const b = row.children[i];
        b.dataset.on = c.on ? "true" : "false";
        b.disabled = disabled;
      });
    },
  };
}

const MINUS = "M5 12h14";
const PLUS = "M12 5v14M5 12h14";

export function createLitterScreens(panel) {
  const host = panel.host;

  // ---- Main screen ------------------------------------------------------------ //

  const node = el("section", "p-litter");
  const info = el("div", "p-card p-litter-info");
  const word = el("div", "p-litter-word");
  const sub = el("div", "p-litter-sub");
  const gaugeBox = el("div", "p-litter-gauges");
  const gauges = [0, 1].map(() => {
    const row = el("div", "p-litter-gauge");
    const name = el("span", "p-litter-gname");
    const bar = el("div", "p-litter-bar");
    const fill = el("i");
    bar.append(fill);
    const pct = el("b", "p-litter-gpct");
    row.append(name, bar, pct);
    gaugeBox.append(row);
    return { row, name, bar, fill, pct };
  });
  const note = el("div", "p-litter-note");
  const buttons = el("div", "p-litter-btns");
  let arm = null;
  let armTimer = null;
  const actionButtons = [0, 1].map((slot) => {
    const b = button("p-litter-btn", "", () => onTap(slot));
    buttons.append(b);
    return b;
  });
  info.append(word, sub, gaugeBox, note, buttons);

  const side = el("div", "p-card p-litter-side");
  const catsTitle = el("div", "p-litter-h", "Cats");
  const cats = el("div", "p-litter-cats");
  const recentTitle = el("div", "p-litter-h", "Recent");
  const recent = el("div", "p-litter-recent");
  const open = button("p-litter-open", "Settings", () => {
    window.location.hash = "#litter-settings";
  });
  side.append(catsTitle, cats, recentTitle, recent, open);
  node.append(info, side);

  let current = null;

  async function onTap(slot) {
    if (!current || host.litterBusy()) return;
    const b = current.buttons[slot];
    if (!b) return;
    arm = litterArm(arm, { type: "tap", action: b.action, disabled: b.disabled }, Date.now());
    clearTimeout(armTimer);
    if (arm.armed) {
      armTimer = setTimeout(() => {
        arm = litterArm(arm, { type: "tick" }, Date.now());
        renderMain();
      }, ARM_MS + 20);
    }
    if (arm.send) {
      const action = arm.sendAction;
      arm = null;
      renderMain();
      // The second tap is the confirm: the command goes straight out, once.
      await host.litterRun(action);
    }
    renderMain();
  }

  function renderMain() {
    const view = host.litterView();
    if (!view) return;
    current = mainView(view);
    arm = litterArm(arm, { type: "tick" }, Date.now());
    const ready = current.mode === "ready";
    word.dataset.tone = current.tone;
    setText(word, current.word);
    setText(sub, current.sub || "");
    gaugeBox.hidden = !ready;
    current.gauges.forEach((g, i) => {
      setText(gauges[i].name, g.name);
      setText(gauges[i].pct, g.pct === null ? "--" : `${g.pct}%`);
      gauges[i].fill.style.width = `${g.pct || 0}%`;
      gauges[i].bar.dataset.warn = g.warn ? "true" : "false";
    });
    setText(note, ready ? host.litterNotice() : "");
    note.hidden = !ready || !note.textContent;
    buttons.hidden = !ready;
    actionButtons.forEach((b, i) => {
      const spec = current.buttons[i];
      b.hidden = !spec;
      if (!spec) return;
      const armed = arm.armed && arm.action === spec.action;
      b.dataset.armed = armed ? "true" : "false";
      b.disabled = (spec.disabled || host.litterBusy()) && !armed;
      setText(b, armed ? arm.label : spec.label);
    });
    side.hidden = !ready;
    node.dataset.solo = ready ? "false" : "true";
    const catsKey = JSON.stringify([current.cats, current.recent]);
    if (side.dataset.key !== catsKey) {
      side.dataset.key = catsKey;
      cats.replaceChildren(
        ...current.cats.map((c) => {
          const row = el("div", "p-litter-cat");
          const who = el("span", "p-litter-catname", c.name);
          who.append(el("small", "", c.lastVisit));
          row.append(who, el("b", "", c.weightText));
          return row;
        }),
      );
      recent.replaceChildren(...current.recent.map((line) => el("div", "p-litter-line", line)));
    }
    open.disabled = !current.settingsEnabled;
  }

  panel.register("litter", node, renderMain);

  // ---- Robot settings ---------------------------------------------------------- //

  const screen = el("section", "p-litter-set");
  const head = el("div", "p-litter-sethead");
  const back = button("p-litter-back", "", () => {
    window.location.hash = "#litter";
  });
  back.append(icon("back", 28), el("span", "", "Litter"));
  head.append(back, el("span", "p-litter-h", "Robot settings"));
  const grid = el("div", "p-litter-grid");

  function tile(title) {
    const t = el("div", "p-card p-litter-tile");
    if (title) t.append(el("div", "p-litter-h", title));
    grid.append(t);
    return t;
  }

  function stepRow(label, key) {
    const row = el("div", "p-litter-step");
    const lbl = el("span", "p-litter-slbl", label);
    const controls = el("div", "p-litter-sctl");
    const minus = button("p-litter-sbtn", "", () => change(-1));
    minus.setAttribute("aria-label", `${label} lower`);
    minus.append(icon(MINUS, 28));
    const value = el("b", "p-litter-sval");
    const plus = button("p-litter-sbtn", "", () => change(1));
    plus.setAttribute("aria-label", `${label} higher`);
    plus.append(icon(PLUS, 28));
    controls.append(minus, value, plus);
    row.append(lbl, controls);
    function change(dir) {
      const view = host.litterView();
      if (!view) return;
      const s = settingsView(view);
      const tileState = key === "night_light_brightness" ? s.brightness : s.volume;
      const next = stepPercent(tileState.value, dir);
      if (next !== null) host.litterEdit({ [key]: next }, { delayMs: 400 });
    }
    return { row, minus, plus, value };
  }

  function switchRow(onTap) {
    const row = el("div", "p-litter-swrow");
    const lbl = el("span", "p-litter-slbl");
    const sw = button("p-litter-sw", "", onTap);
    sw.setAttribute("role", "switch");
    row.append(lbl, sw);
    return { row, lbl, sw };
  }

  const nightTile = tile("Night light");
  const night = chipRow((value) => host.litterEdit({ night_light_mode: value }, { delayMs: 0 }));
  const brightness = stepRow("Brightness", "night_light_brightness");
  nightTile.append(night.row, brightness.row);

  const waitTile = tile("Wait after a visit");
  const wait = chipRow((value) => host.litterEdit({ wait_time: value }, { delayMs: 0 }));
  const volume = stepRow("Volume", "volume");
  waitTile.append(wait.row, volume.row);

  const lockTile = tile("");
  const lock = switchRow(() => {
    const on = lock.sw.getAttribute("aria-checked") !== "true";
    host.litterEdit({ panel_lock: on }, { delayMs: 0 });
  });
  setText(lock.lbl, "Panel lock");
  lockTile.append(lock.row);

  const sleepTile = tile("");
  const sleep = switchRow(() => {
    const on = sleep.sw.getAttribute("aria-checked") !== "true";
    host.litterEdit({ sleep_mode: on }, { delayMs: 0 });
  });
  sleepTile.append(sleep.row);

  const setNote = el("div", "p-litter-note p-litter-setnote");
  screen.append(head, grid, setNote);

  function renderSettings() {
    const view = host.litterView();
    if (!view) return;
    const s = settingsView(view);
    night.set(s.night.chips, s.disabled);
    wait.set(s.wait.chips, s.disabled);
    for (const [ctl, t] of [[brightness, s.brightness], [volume, s.volume]]) {
      setText(ctl.value, t.text);
      ctl.minus.disabled = s.disabled || t.minusDisabled;
      ctl.plus.disabled = s.disabled || t.plusDisabled;
    }
    for (const [ctl, t, label] of [[lock, s.lock, "Panel lock"], [sleep, s.sleep, s.sleep.label]]) {
      setText(ctl.lbl, label);
      ctl.sw.setAttribute("aria-checked", t.on ? "true" : "false");
      ctl.sw.disabled = t.disabled;
    }
    // Why a change was refused, or that it is still waiting, then the last command line.
    const text = host.litterSettingsNotice() || host.litterNotice();
    setText(setNote, text);
    setNote.hidden = !text;
  }

  panel.register("litter-settings", screen, renderSettings);
}
