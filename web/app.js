// NOVA's dashboard. The server (webapp.py) sends everything ready to show;
// this draws the chosen page and redraws it only when something changed.
"use strict";

const REFRESH_MS = 3000;

// Page key: title, color, icon path, and text for when there's nothing to show.
const PAGES = {
  overview: ["Overview", "blue", "M3 11 12 4l9 7M6 9v11h12V9", ""],
  messages: ["Messages", "green", "M4 5h16v11H9l-5 4z", "NOVA hasn't said anything yet."],
  memories: ["Memories", "purple", "M7 4h10v16l-5-4-5 4z", "No memories yet."],
  servers: ["Servers", "indigo", "M9 4 7 20M17 4l-2 16M4 9h17M3 15h17", "No servers yet. Is the bot running?"],
  sleep: ["Sleep", "teal", "M20 14A8 8 0 1 1 10 4a7 7 0 0 0 10 10z", "Sleep is turned off in config.yaml."],
  followups: ["Follow-ups", "orange", "M4 12l5 5L20 6", "Nothing planned. She adds these when people mention upcoming things."],
  people: ["People", "pink", "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c0-5 4-7 8-7s8 2 8 7", "No notes on anyone yet."],
};
const MEMORY_COLORS = { quick_note: "yellow", short_term: "blue", long_term: "purple" };
const AVATAR_COLORS = ["blue", "green", "orange", "purple", "pink", "teal", "indigo"];

const $ = (id) => document.getElementById(id);
let state = null;
let drawn = "";

// ----- Drawing -----------------------------------------------------------------

/** Make an element. Text is always added as text, never as HTML. */
function el(tag, className = "", ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((child) => child !== null && child !== ""));
  return node;
}

function button(text, className, onClick) {
  const node = el("button", className, text);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

function icon(path) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
  const look = { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" };
  for (const [name, value] of Object.entries(look)) svg.setAttribute(name, value);
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}

const line = (name, when = "", ...extra) =>
  el("div", "line", el("span", "name", name), ...extra, when ? el("span", "when", when) : "");
const row = (...children) => el("li", "row", ...children);

function section(title, rows, className = "") {
  return el("section", `section ${className}`, title ? el("h2", "", title) : "", el("ul", "group", ...rows));
}

/** Update a countdown, like "Back in 4:05" or "Wakes up in 5:12:09". */
function showTimeLeft(node) {
  const seconds = Math.max(0, Math.ceil((Number(node.dataset.until) - Date.now()) / 1000));
  const parts = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
  if (!parts[0]) parts.shift();
  const time = parts.map((part, index) => (index ? String(part).padStart(2, "0") : part)).join(":");
  node.textContent = seconds ? `${node.dataset.label} ${time}` : "Any second now…";
}

const listOrEmpty = (rows, text) => (rows.length ? rows : [el("li", "empty", text)]);

const DRAW = {
  overview({ tiles, recent, coming }) {
    const brief = (item) =>
      row(el("span", `dot ${item.color}`), el("div", "body", line(item.title, item.when), el("p", "detail", item.detail)));
    const grid = tiles.map((tile) => {
      const node = el("section", `tile ${tile.color}`, el("h2", "", tile.title), el("p", "value", tile.value));
      if (tile.energy !== undefined) {
        const level = tile.energy > 60 ? "green" : tile.energy > 30 ? "yellow" : "red";
        const bar = el("progress", level);
        bar.max = 100;
        bar.value = tile.energy;
        bar.setAttribute("aria-label", "Energy");
        node.append(bar);
      }
      if (tile.countdown) {
        const left = el("p", "countdown");
        left.dataset.label = tile.countdown.label;
        left.dataset.until = tile.countdown.until;
        showTimeLeft(left);
        node.append(left);
      }
      node.append(el("p", "sub", tile.sub));
      return node;
    });
    return [
      el("div", "tiles", ...grid),
      el(
        "div",
        "columns",
        section("Recent messages", listOrEmpty(recent.map(brief), "Nothing sent yet"), "brief"),
        section("Coming up", listOrEmpty(coming.map(brief), "Nothing planned"), "brief"),
      ),
    ];
  },

  messages: ({ groups }) =>
    groups.map((group) =>
      section(group.title, group.rows.map((m) => row(el("div", "body", line(m.title, m.when), el("p", "detail", m.text))))),
    ),

  memories({ items }) {
    const names = Object.fromEntries(state.memory_types.map((type) => [type.value, type.label]));
    const rows = items.map((memory) => {
      const secret = memory.tags.find((tag) => tag.startsWith("private:"));
      const tags = memory.tags.filter((tag) => !tag.startsWith("private:"));
      const stars = el("span", "stars", "★".repeat(memory.importance));
      stars.setAttribute("role", "img");
      stars.setAttribute("aria-label", `Importance ${memory.importance} of 5`);
      const edit = button("Edit", "quiet blue", () => openEditor(memory));
      const remove = button("Delete", "quiet red", () => askDelete(memory));
      edit.setAttribute("aria-label", `Edit: ${short(memory.content, 60)}`);
      remove.setAttribute("aria-label", `Delete: ${short(memory.content, 60)}`);
      const top = el(
        "div",
        "line",
        el("span", `badge ${MEMORY_COLORS[memory.type] || "gray"}`, names[memory.type] || memory.type),
        stars,
        secret ? el("span", "detail quiet", `Private to @${secret.slice(8)}`) : "",
        el("span", "when", memory.when),
        el("span", "", edit, remove),
      );
      return row(
        el("div", "body memory", top, el("p", "content", memory.content), tags.length ? el("p", "tags", tags.map((t) => `#${t}`).join("   ")) : ""),
      );
    });
    return rows.length ? [section("", rows)] : [];
  },

  servers: ({ groups }) =>
    groups.map((group) =>
      section(group.title, listOrEmpty(group.rows.map((c) => row(el("div", "body", line(c.title, c.when)))), "No channels")),
    ),

  sleep({ nights }) {
    const rows = nights.map((night) => {
      const top = line(night.label, night.hours ? `${night.times}  (${night.hours})` : night.times, el("span", "detail quiet", night.date));
      const badges = [
        night.now ? el("span", "badge purple", "Sleep time now") : "",
        night.changed ? el("span", "badge orange", "Changed by NOVA") : "",
      ].filter(Boolean);
      return row(el("div", "body", top, badges.length ? el("div", "line", ...badges) : ""));
    });
    return rows.length ? [section("This week", rows)] : [];
  },

  followups({ items }) {
    const rows = items.map((item) =>
      row(el("span", "dot orange"), el("div", "body", line(item.title, item.when), el("p", `detail ${item.late ? "late" : ""}`, item.detail))),
    );
    return rows.length ? [section("", rows)] : [];
  },

  people({ items }) {
    const rows = items.map((person) => {
      const sum = [...person.username].reduce((total, letter) => total + letter.codePointAt(0), 0);
      const avatar = el("span", `avatar ${AVATAR_COLORS[sum % AVATAR_COLORS.length]}`, ([...person.username][0] || "?").toUpperCase());
      avatar.setAttribute("aria-hidden", "true");
      const body = el("div", "body", line(`@${person.username}`, person.seen, person.nickname ? el("span", "nickname", person.nickname) : ""));
      if (person.notes.length) body.append(el("p", "detail", person.notes.join(" · ")));
      if (person.private_notes.length) body.append(el("p", "detail quiet", `Only in DMs: ${person.private_notes.join(" · ")}`));
      if (!person.notes.length && !person.private_notes.length) body.append(el("p", "detail quiet", "No notes yet"));
      return row(avatar, body);
    });
    return rows.length ? [section("", rows)] : [];
  },
};

function short(text, limit) {
  const letters = [...text.replace(/\s+/g, " ").trim()];
  return letters.length <= limit ? letters.join("") : `${letters.slice(0, limit - 1).join("")}…`;
}

const currentPage = () => {
  const key = location.hash.slice(1);
  return Object.hasOwn(PAGES, key) ? key : "overview";
};

function buildNav() {
  for (const [key, [title, color, path]] of Object.entries(PAGES)) {
    const link = el("a", color, icon(path), title, el("span", "count"));
    link.href = `#${key}`;
    $("nav").append(link);
  }
}

function draw() {
  const key = currentPage();
  const [title, , , emptyText] = PAGES[key];
  $("title").textContent = title;
  document.title = key === "overview" ? "NOVA" : `${title} · NOVA`;
  $("new-memory").hidden = key !== "memories" || !state;
  for (const link of $("nav").children) {
    const chosen = link.hash === `#${key}`;
    if (chosen) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    const count = state?.pages[link.hash.slice(1)].count;
    link.lastChild.textContent = count || "";
  }
  if (!state) return;

  const { connection, pages, updated } = state;
  if ($("connection").textContent !== connection.label) $("connection").textContent = connection.label;
  $("connection").className = connection.color;
  $("updated").textContent = `Updated ${updated}`;
  $("subtitle").textContent = key === "overview" ? connection.detail : pages[key].subtitle;

  const signature = JSON.stringify([key, connection.online, pages[key]]);
  if (signature === drawn) return;
  // Don't pull a button out from under the keyboard: keep focus on the same one.
  const buttons = () => [...$("page").querySelectorAll("button")];
  const label = $("page").contains(document.activeElement) ? document.activeElement.getAttribute("aria-label") : null;
  drawn = signature;
  const content = DRAW[key](pages[key]);
  $("page").className = connection.online ? "" : "offline";
  $("page").replaceChildren(...(content.length ? content : [el("p", "empty", emptyText)]));
  if (label) buttons().find((node) => node.getAttribute("aria-label") === label)?.focus();
}

// ----- Talking to the server --------------------------------------------------------

function showProblem(text) {
  if ($("problem").textContent !== text) $("problem").textContent = text;
  $("problem").hidden = !text;
}

async function refresh() {
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    if (!response.ok) throw new Error();
    state = await response.json();
  } catch {
    showProblem("Can't reach NOVA's web app, so this may be out of date. Trying again…");
    return;
  }
  showProblem("");
  draw();
}

async function keepRefreshing() {
  if (!document.hidden) await refresh();
  setTimeout(keepRefreshing, REFRESH_MS);
}

/** Send a change. Returns {status, error, ...}; status 0 means the server is unreachable. */
async function send(method, path, body) {
  try {
    const response = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json", "X-Requested-With": "nova" },
      body: body ? JSON.stringify(body) : undefined,
    });
    return { ...(await response.json()), status: response.status };
  } catch {
    return { status: 0, error: "Can't reach NOVA's web app. Try again in a moment." };
  }
}

// ----- Editing memories ---------------------------------------------------------------

let editing = null;

function segments(box, name, options) {
  box.replaceChildren(
    ...options.map(({ value, label, says }) => {
      const input = el("input");
      Object.assign(input, { type: "radio", name, value });
      if (says) input.setAttribute("aria-label", says);
      return el("label", "", input, label);
    }),
  );
}

const pick = (name, value) => (document.querySelector(`input[name="${name}"][value="${value}"]`).checked = true);
const picked = (name) => document.querySelector(`input[name="${name}"]:checked`).value;

function showKeep() {
  $("keep").textContent = state.memory_types.find((type) => type.value === picked("kind")).keep;
}

function openEditor(memory) {
  editing = memory;
  segments($("kinds"), "kind", state.memory_types);
  segments($("stars"), "importance", [1, 2, 3, 4, 5].map((n) => ({ value: n, label: `${n}★`, says: `${n} of 5` })));
  pick("kind", memory?.type || "long_term");
  pick("importance", memory?.importance || 1);
  showKeep();
  $("content").value = memory?.content || "";
  $("tags").value = memory?.tags.join(", ") || "";
  $("editor-title").textContent = memory ? "Edit memory" : "New memory";
  $("save").textContent = memory ? "Save changes" : "Add memory";
  $("editor-error").textContent = "";
  $("editor").showModal();
  $("content").focus();
}

async function save(event) {
  event.preventDefault();
  const values = {
    content: $("content").value,
    type: picked("kind"),
    importance: Number(picked("importance")),
    tags: $("tags").value.split(","),
  };
  $("save").disabled = true;
  const path = editing ? `/api/memories/${editing.id}` : "/api/memories";
  const result = editing
    ? await send("PUT", path, { ...values, updated_at: editing.updated_at })
    : await send("POST", path, values);
  $("save").disabled = false;

  const finish = () => {
    $("editor").close();
    refresh();
  };
  if (result.status === 404) {
    confirmFirst("This memory is gone", "NOVA archived or deleted it while you were editing. Save your version as a new memory?", "Save as new", "primary", () => send("POST", "/api/memories", values), finish);
  } else if (result.status === 409) {
    confirmFirst("NOVA changed this memory", `While you were editing, it became:\n\n“${short(result.current, 200)}”\n\nReplace it with yours?`, "Replace", "primary", () => send("PUT", path, values), finish);
  } else if (result.error) {
    $("editor-error").textContent = result.error;
  } else {
    finish();
  }
}

function askDelete(memory) {
  confirmFirst("Delete this memory?", `“${short(memory.content, 200)}”\n\nNOVA will forget it. A copy is kept in memories_archive.db.`, "Delete", "danger", () => send("DELETE", `/api/memories/${memory.id}`), refresh);
}

/** Ask before doing something; stays open and says why if it fails. */
function confirmFirst(title, text, okText, okClass, action, done) {
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-error").textContent = "";
  const ok = $("confirm-ok");
  ok.textContent = okText;
  ok.className = okClass;
  ok.disabled = false;
  ok.onclick = async () => {
    ok.disabled = true;
    const result = await action();
    ok.disabled = false;
    if (result.error) {
      $("confirm-error").textContent = result.error;
      return;
    }
    $("confirm").close();
    done();
  };
  $("confirm").showModal();
}

// ----- Start ------------------------------------------------------------------------------

buildNav();
draw();
$("new-memory").addEventListener("click", () => openEditor(null));
$("editor").querySelector("form").addEventListener("submit", save);
$("kinds").addEventListener("change", showKeep);
$("content").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) $("save").click();
});
for (const node of document.querySelectorAll("[data-close]")) node.addEventListener("click", () => node.closest("dialog").close());
addEventListener("hashchange", () => {
  draw();
  scrollTo(0, 0);
  // On phones the pages are in a strip that scrolls sideways.
  $("nav").querySelector("[aria-current]").scrollIntoView({ block: "nearest", inline: "center" });
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
setInterval(() => document.querySelectorAll(".countdown").forEach(showTimeLeft), 1000);
keepRefreshing();
