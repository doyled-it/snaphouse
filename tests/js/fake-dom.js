// A tiny DOM for the tests that run litter-card.js and panel-litter.js under node.
// Not a test file (no .test.js suffix). It supports only what those modules use.

class TextNode {
  constructor(text) {
    this.textContent = text;
  }
}

function matches(el, sel) {
  if (!(el instanceof FakeElement)) return false;
  const attr = sel.match(/^\[([\w-]+)="([^"]*)"\]$/);
  if (attr) return el.getAttribute(attr[1]) === attr[2];
  if (sel.startsWith(".")) return el.className.split(/\s+/).includes(sel.slice(1));
  return el.tagName === sel.toUpperCase();
}

export class FakeElement {
  constructor(tag = "div", doc = null) {
    this.tagName = tag.toUpperCase();
    this.ownerDocument = doc;
    this.children = [];
    this.parentElement = null;
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.className = "";
    this.dataset = {};
    this.style = {};
    this.attrs = {};
    this.listeners = {};
    this._text = "";
    const self = this;
    this.classList = {
      add(...names) {
        const set = new Set(self.className.split(/\s+/).filter(Boolean));
        for (const n of names) set.add(n);
        self.className = [...set].join(" ");
      },
      remove(...names) {
        const set = new Set(self.className.split(/\s+/).filter(Boolean));
        for (const n of names) set.delete(n);
        self.className = [...set].join(" ");
      },
      contains(name) {
        return self.className.split(/\s+/).includes(name);
      },
      toggle(name, on) {
        const set = new Set(self.className.split(/\s+/).filter(Boolean));
        if (on === undefined ? !set.has(name) : on) set.add(name);
        else set.delete(name);
        self.className = [...set].join(" ");
      },
    };
  }

  get textContent() {
    return this._text + this.children.map((c) => c.textContent).join("");
  }

  set textContent(value) {
    this.children = [];
    this._text = String(value);
  }

  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }

  getAttribute(k) {
    return k in this.attrs ? this.attrs[k] : null;
  }

  removeAttribute(k) {
    delete this.attrs[k];
  }

  prepend(...nodes) {
    for (const n of nodes) if (n instanceof FakeElement) n.parentElement = this;
    this.children.unshift(...nodes);
  }

  closest() {
    return null;
  }

  hasAttribute(k) {
    return k in this.attrs;
  }

  get clientWidth() {
    return 800;
  }

  append(...nodes) {
    for (const n of nodes) {
      if (n instanceof FakeElement) n.parentElement = this;
      this.children.push(n);
    }
  }

  appendChild(node) {
    this.append(node);
    return node;
  }

  get firstChild() {
    return this.children[0] || null;
  }

  get nextSibling() {
    const kin = this.parentElement ? this.parentElement.children : [];
    return kin[kin.indexOf(this) + 1] || null;
  }

  remove() {
    const kin = this.parentElement ? this.parentElement.children : null;
    if (kin && kin.includes(this)) kin.splice(kin.indexOf(this), 1);
    this.parentElement = null;
  }

  insertBefore(node, ref) {
    if (node instanceof FakeElement) node.remove();
    const at = ref ? this.children.indexOf(ref) : -1;
    if (node instanceof FakeElement) node.parentElement = this;
    if (at < 0) this.children.push(node);
    else this.children.splice(at, 0, node);
    return node;
  }

  replaceWith(node) {
    const parent = this.parentElement;
    if (!parent) return;
    parent.insertBefore(node, this);
    this.remove();
  }

  replaceChildren(...nodes) {
    this.children = [];
    this._text = "";
    this.append(...nodes);
  }

  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }

  async dispatch(type, event = {}) {
    for (const fn of this.listeners[type] || []) await fn({ preventDefault() {}, target: this, ...event });
  }

  click() {
    return this.dispatch("click");
  }

  focus() {}

  all() {
    return this.children.flatMap((c) => (c instanceof FakeElement ? [c, ...c.all()] : []));
  }

  querySelectorAll(sel) {
    return this.all().filter((e) => matches(e, sel));
  }

  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
}

export function fakeDocument() {
  const byId = new Map();
  const root = new FakeElement("body");
  const doc = {
    activeElement: null,
    byId,
    root,
    createElement: (tag) => new FakeElement(tag, doc),
    createElementNS: (_ns, tag) => new FakeElement(tag, doc),
    createTextNode: (t) => new TextNode(t),
    getElementById: (id) => byId.get(id) || null,
    querySelector: (sel) => root.querySelector(sel),
    add(id, tag = "div", parent = root) {
      const el = new FakeElement(tag, doc);
      el.id = id;
      byId.set(id, el);
      parent.append(el);
      return el;
    },
  };
  return doc;
}

// Every text and value the page holds right now, for "the password is nowhere" checks.
export function everything(doc) {
  const out = [];
  for (const el of [doc.root, ...doc.root.all()]) {
    out.push(el._text, String(el.value ?? ""), JSON.stringify(el.attrs), JSON.stringify(el.dataset));
  }
  return out.join("\n");
}
