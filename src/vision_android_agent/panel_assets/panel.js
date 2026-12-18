"use strict";

// Every string from the server goes in as text (textContent), never as HTML: log lines and the
// model's notes can carry whatever was on the device screen.

const $ = (id) => document.getElementById(id);
const TRUE_WORDS = ["1", "true", "yes", "on"];
const SKILL_LABELS = {
  custom: "Custom task",
  login: "Sign in",
  "open-screen": "Open a screen",
  search: "Search in app",
};

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) if (child !== null && child !== undefined) node.append(child);
  return node;
}

let locked = false;
let offline = false;
let lastStatus = null; // the last status the server reported
let stepsShown = 0;
const run = { screen: null, lastStep: null, lastStepNumber: 0, hasResult: false };

// --- Server calls ---------------------------------------------------------------------------

async function api(path, body) {
  const init = body === undefined
    ? {}
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new Error("the panel is not reachable: is it still running?");
  }
  if (response.status === 401) {
    lock();
    throw new Error("locked");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `${response.status} ${response.statusText}`);
  return data;
}

function lock() {
  locked = true;
  $("locked").classList.remove("hidden");
  updateButtons();
}

function say(id, text, kind = "") {
  const node = $(id);
  node.textContent = text;
  node.className = `msg ${kind}`;
  if (kind === "ok") setTimeout(() => { if (node.textContent === text) node.textContent = ""; }, 4000);
}

// --- Credentials ----------------------------------------------------------------------------

function secretBadge(secret) {
  if (!secret.set) return secret.remembered ? "saved, not loaded" : "not set";
  switch (secret.source) {
    case "environment": return "Environment / .env";
    case "keyring": return "Keyring";
    default: return secret.remembered ? "Saved in keyring" : "This session";
  }
}

function renderSecrets(state) {
  const box = $("secrets");
  box.replaceChildren();
  for (const secret of state.secrets) {
    const input = el("input", {
      type: "password",
      id: `secret-${secret.name}`,
      autocomplete: "new-password",
      spellcheck: false,
      placeholder: secret.set ? "Paste to replace" : "Paste to set",
      dataset: { name: secret.name },
    });
    const show = el("button", { type: "button", class: "ghost small", textContent: "Show" });
    show.addEventListener("click", () => {
      const hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      show.textContent = hidden ? "Hide" : "Show";
    });
    const forget = el("button", {
      type: "button",
      class: "ghost small",
      textContent: "Forget",
      disabled: !secret.set && !secret.remembered,
    });
    forget.addEventListener("click", () => forgetSecret(secret));

    box.append(el("div", { class: "secret" },
      el("div", { class: "secret-head" },
        el("label", { htmlFor: input.id, title: secret.name, textContent: secret.label }),
        el("span", { class: `badge ${secret.set ? "set" : "unset"}`, textContent: secretBadge(secret) })),
      el("div", { class: "secret-row" }, input, show, forget),
      el("div", { class: "field-help", textContent: secret.help })));
  }

  const keyring = state.keyring;
  $("keyring-name").textContent = keyring.available ? keyring.name : "a keyring (none found)";
  $("remember").disabled = !keyring.available;
  $("remember-label").title = keyring.available
    ? "Stored by the operating system, encrypted for your user account. Never written to a file."
    : "No system keyring was found: values stay in memory until the panel stops.";
}

async function saveSecrets() {
  const values = {};
  for (const input of document.querySelectorAll("#secrets input")) {
    if (input.value.trim()) values[input.dataset.name] = input.value;
  }
  if (Object.keys(values).length === 0) return say("secrets-msg", "Paste a value first.", "bad");
  try {
    const data = await api("/api/secrets", { values, remember: $("remember").checked });
    renderSecrets(data.state); // fresh, empty inputs: the values leave the page
    say("secrets-msg", `Saved: ${data.saved.join(", ")}`, "ok");
  } catch (error) {
    say("secrets-msg", error.message, "bad");
  }
}

async function forgetSecret(secret) {
  let question = `Forget ${secret.name}?`;
  if (secret.source === "environment") {
    question += "\n\nIt comes from .env or the environment, so it returns on the next start. Remove it there to forget it for good.";
  } else if (secret.remembered) {
    question += "\n\nIts saved copy is removed from the keyring too.";
  }
  if (!confirm(question)) return;
  try {
    const data = await api("/api/secrets/forget", { names: [secret.name] });
    renderSecrets(data.state);
    say("secrets-msg", `Forgot ${secret.name}`, "ok");
  } catch (error) {
    say("secrets-msg", error.message, "bad");
  }
}

// --- Settings -------------------------------------------------------------------------------

function isTrue(text) {
  return TRUE_WORDS.includes(String(text).trim().toLowerCase());
}

function renderSettings(state) {
  const box = $("settings");
  const expandedGroups = new Set(
    Array.from(box.querySelectorAll("details[open]"), (group) => group.dataset.group),
  );
  box.replaceChildren();
  const groups = new Map();
  for (const field of state.fields) {
    if (!groups.has(field.group)) groups.set(field.group, []);
    groups.get(field.group).push(field);
  }
  for (const [group, fields] of groups) {
    const collapsible = group === "Advanced" || group === "Model";
    const container = collapsible
      ? el("details", { class: "group", dataset: { group }, open: expandedGroups.has(group) },
        el("summary", { textContent: group }))
      : el("div", { class: "group" });
    for (const field of fields) container.append(renderField(field));
    box.append(container);
  }
  const skill = $("field-TASK_SKILL");
  const task = $("field-TASK_GOAL");
  const taskPlaceholders = {
    login: "Optional. Describe the screen that confirms sign-in.",
    "open-screen": "Name the screen to open, e.g. Settings > Notifications.",
    search: "Enter the search query and any result you expect to see.",
  };
  const updateTaskPlaceholder = () => {
    task.placeholder = taskPlaceholders[skill.value] || task.dataset.default;
    task.setAttribute("aria-required", String(skill.value === "open-screen" || skill.value === "search"));
  };
  skill.addEventListener("change", updateTaskPlaceholder);
  updateTaskPlaceholder();
  $("env-file").textContent = state.env_file;
  $("env-file").title = state.env_file;
  loadDevices();
}

function renderField(field) {
  const id = `field-${field.name}`;
  const help = field.help ? el("div", { id: `${id}-help`, class: "field-help", textContent: field.help }) : null;
  const data = { name: field.name, kind: field.kind, original: field.value, default: field.default };
  let control;
  let wrapper = null;

  switch (field.kind) {
    case "bool": {
      control = el("input", { id, type: "checkbox", checked: isTrue(field.value || field.default), dataset: data });
      wrapper = el("label", { htmlFor: id, title: field.name }, control, el("span", { textContent: field.label }));
      break;
    }
    case "textarea":
      control = el("textarea", { id, rows: 3, value: field.value, placeholder: field.default, dataset: data });
      break;
    case "number":
      control = el("input", { id, type: "text", inputMode: "decimal", value: field.value, placeholder: field.default, dataset: data });
      break;
    case "select": {
      control = el("select", { id, dataset: data });
      const wanted = (field.value || field.default).toLowerCase();
      for (const option of field.options) {
        const isDefault = option.toLowerCase() === field.default.toLowerCase();
        const label = field.name === "TASK_SKILL"
          ? SKILL_LABELS[option] || option
          : isDefault ? `${option} (default)` : option;
        control.append(el("option", { value: option, textContent: label }));
        if (option.toLowerCase() === wanted) control.value = option;
      }
      break;
    }
    case "device": {
      control = el("select", { id, dataset: data });
      fillDevices(control, [], field.value);
      const refresh = el("button", { type: "button", class: "ghost small", textContent: "Refresh" });
      refresh.addEventListener("click", loadDevices);
      wrapper = el("div", { class: "device-row" }, control, refresh);
      break;
    }
    default:
      control = el("input", { id, type: "text", value: field.value, placeholder: field.default, spellcheck: false, dataset: data });
  }
  if (help) control.setAttribute("aria-describedby", help.id);
  if (field.kind === "bool") return el("div", { class: "field bool" }, wrapper, help);
  return el("div", { class: "field" },
    el("label", { htmlFor: id, title: field.name, textContent: field.label }), wrapper || control, help);
}

function collectSettings() {
  const values = {};
  for (const control of document.querySelectorAll("#settings [data-name]")) {
    const { name, kind, original, default: fallback } = control.dataset;
    let value = kind === "bool" ? (control.checked ? "true" : "false") : control.value;
    // A field left at its default stays unset, so .env does not fill up with defaults.
    if (original === "" && (kind === "bool" || kind === "select")) {
      const same = kind === "bool" ? isTrue(value) === isTrue(fallback) : value.toLowerCase() === fallback.toLowerCase();
      if (same) value = "";
    }
    values[name] = value;
  }
  return values;
}

async function applySettings(save) {
  try {
    const data = await api("/api/settings", { values: collectSettings(), save });
    renderSettings(data.state);
    say("settings-msg", save ? "Saved to .env" : "Applied", "ok");
    return true;
  } catch (error) {
    say("settings-msg", error.message, "bad");
    return false;
  }
}

function fillDevices(select, devices, current) {
  select.replaceChildren(el("option", { value: "", textContent: "Auto (one device)" }));
  for (const device of devices) {
    const label = device.state === "device" ? device.serial : `${device.serial} (${device.state})`;
    select.append(el("option", { value: device.serial, textContent: label }));
  }
  if (current && !devices.some((device) => device.serial === current)) {
    select.append(el("option", { value: current, textContent: `${current} (not connected)` }));
  }
  select.value = current || "";
}

async function loadDevices() {
  const select = document.querySelector('#settings [data-name="ADB_SERIAL"]');
  if (!select) return;
  const current = select.value;
  try {
    const data = await api("/api/devices");
    fillDevices(select, data.devices, current);
    if (data.error) say("settings-msg", `adb: ${data.error}`, "bad");
  } catch (error) {
    if (!locked) say("settings-msg", error.message, "bad");
  }
}

// --- Run control ----------------------------------------------------------------------------

// The status shown always comes from the event stream, which is ordered. A POST's own answer
// can arrive after a newer status event (a stop that finishes at once), so it is not applied.

async function startRun() {
  $("run-button").disabled = true;
  if (!(await applySettings(false))) {
    $("settings-tab").click();
    $("settings-tab").focus();
    return updateButtons();
  }
  try {
    await api("/api/run", {});
  } catch (error) {
    showBanner(error.message, "bad");
    updateButtons();
  }
}

async function stopRun() {
  $("stop-button").disabled = true;
  try {
    await api("/api/stop", {});
  } catch (error) {
    showBanner(error.message, "bad");
    updateButtons();
  }
}

function showBanner(text, kind) {
  const banner = $("banner");
  banner.textContent = text;
  banner.className = `banner ${kind}`;
}

function hideBanner() {
  $("banner").className = "banner hidden";
}

function applyStatus(status, report) {
  const starting = status === "running" && lastStatus !== "running" && lastStatus !== "stopping";
  if (starting) resetRunView();
  lastStatus = status;

  const pill = $("status-pill");
  let label = { idle: "Idle", running: "Running", stopping: "Stopping…" }[status] || status;
  let look = status;
  if (status === "finished" && report) {
    if (report.stopped) [label, look] = ["Stopped", "idle"];
    else if (report.success) [label, look] = ["Success", "success"];
    else [label, look] = ["Failed", "failed"];
    showBanner(report.message, report.stopped ? "neutral" : report.success ? "ok" : "bad");
    if (!run.lastStepNumber) $("now-step").textContent = label;
  } else if (status === "running") {
    hideBanner();
  }
  pill.textContent = label;
  pill.dataset.status = look;
  updateButtons();
}

function setOffline() {
  offline = true;
  const pill = $("status-pill");
  pill.textContent = "Offline";
  pill.dataset.status = "offline";
  updateButtons();
}

function updateButtons() {
  const busy = lastStatus === "running" || lastStatus === "stopping";
  $("run-button").disabled = locked || offline || busy;
  $("stop-button").disabled = locked || offline || lastStatus !== "running";
  for (const id of ["save-secrets", "apply-settings", "save-settings"]) $(id).disabled = locked || offline || busy;
}

// --- Live view ------------------------------------------------------------------------------

function renderShot(screen, points, alt = "Device screenshot") {
  const shot = el("div", { class: "shot" },
    el("img", { src: screen.image, width: screen.width, height: screen.height, alt }));
  points.forEach(([x, y], index) => {
    const marker = el("div", { class: index === 0 ? "marker" : "marker end" });
    marker.style.left = `${((x + 0.5) / screen.width) * 100}%`;
    marker.style.top = `${((y + 0.5) / screen.height) * 100}%`;
    shot.append(marker);
  });
  return shot;
}

function stepThumbnail(screen, points, step) {
  const button = el("button", {
    type: "button", class: "shot-thumb", "aria-label": `View screenshot for step ${step}`,
  }, renderShot(screen, points, ""));
  button.addEventListener("click", () => {
    $("preview-heading").textContent = `Step ${step} screenshot`;
    const box = $("preview-screen");
    box.replaceChildren(renderShot(screen, points));
    $("preview").showModal();
    fitScreen(box);
  });
  return button;
}

function showMainScreen(points) {
  const box = $("screen");
  if (!run.screen) {
    box.replaceChildren(el("div", { class: "screen-empty", textContent: "Run a task to see the device screen." }));
    return;
  }
  box.replaceChildren(renderShot(run.screen, points));
  fitScreen(box);
}

function fitScreen(box) {
  const shot = box.querySelector(".shot");
  if (!shot) return;
  const image = shot.querySelector("img");
  const width = Number(image.getAttribute("width"));
  const height = Number(image.getAttribute("height"));
  const scale = Math.min((box.clientWidth - 32) / width, (box.clientHeight - 32) / height);
  if (scale <= 0) return;
  shot.style.width = `${Math.floor(width * scale)}px`;
  shot.style.height = `${Math.floor(height * scale)}px`;
}

function keepScrolledDown(container, append) {
  const atBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 40;
  append();
  if (atBottom) container.scrollTop = container.scrollHeight;
}

function resetRunView() {
  run.screen = null;
  run.lastStep = null;
  run.lastStepNumber = 0;
  run.hasResult = false;
  stepsShown = 0;
  $("steps").replaceChildren();
  $("steps-count").textContent = "0";
  $("steps-empty").classList.remove("hidden");
  $("screen-size").textContent = "";
  $("now-step").textContent = "Starting…";
  $("now-action").textContent = "";
  $("now-note").textContent = "";
  showMainScreen([]);
}

const handlers = {
  status(message) {
    offline = false;
    applyStatus(message.status, message.report);
  },
  screen(message) {
    run.screen = message;
    $("screen-size").textContent =
      `${message.width}×${message.height} model · ${message.device[0]}×${message.device[1]} device`;
    showMainScreen([]);
  },
  action(message) {
    $("now-step").textContent = `Step ${message.step} / ${message.max_steps}`;
    $("now-action").textContent = message.action;
    $("now-note").textContent = message.note;
    showMainScreen(message.points);
    if (message.step <= run.lastStepNumber) return; // replayed after a reconnect

    const details = el("div", {},
      el("div", { class: "step-title", textContent: `Step ${message.step}` }),
      el("div", { class: "step-action mono", textContent: message.action }),
      message.note ? el("div", { class: "step-note", textContent: message.note }) : null);
    const thumbnail = run.screen ? stepThumbnail(run.screen, message.points, message.step) : null;
    const item = el("li", { class: "step" }, details, thumbnail);
    keepScrolledDown($("tab-steps"), () => $("steps").append(item));
    run.lastStep = details;
    run.lastStepNumber = message.step;
    run.hasResult = false;
    stepsShown += 1;
    $("steps-count").textContent = String(stepsShown);
    $("steps-empty").classList.add("hidden");
  },
  result(message) {
    if (!run.lastStep || run.hasResult || message.step !== run.lastStepNumber) return;
    run.lastStep.append(el("div", { class: `step-result ${message.is_error ? "bad" : ""}`, textContent: message.summary }));
    run.hasResult = true;
  },
  log(message) {
    const line = el("div", { class: `log-line ${message.level}` },
      el("span", { class: "t", textContent: message.time }),
      el("span", { class: "lvl", textContent: message.level }),
      el("span", { class: "m", textContent: message.message }));
    const log = $("log");
    keepScrolledDown($("tab-log"), () => {
      log.append(line);
      while (log.childElementCount > 1000) log.firstElementChild.remove();
    });
  },
};

function connectEvents() {
  const source = new EventSource("/api/events");
  source.onopen = () => {
    // The server replays its status, recent log and latest step on every connection.
    $("log").replaceChildren();
  };
  source.onmessage = (event) => {
    const message = JSON.parse(event.data);
    const handler = handlers[message.kind];
    if (handler) handler(message);
  };
  source.onerror = () => {
    setOffline();
    if (source.readyState === EventSource.CLOSED) {
      // The browser gave up (the panel restarted with a new link, or it is down): check why.
      setTimeout(async () => {
        try {
          await api("/api/state");
          connectEvents();
        } catch {
          if (!locked) setTimeout(connectEvents, 3000);
        }
      }, 1000);
    }
  };
}

async function refreshState() {
  const state = await api("/api/state");
  $("version").textContent = `v${state.version}`;
  renderSecrets(state);
  renderSettings(state);
  applyStatus(state.status, state.report);
  return state;
}

// --- Start ----------------------------------------------------------------------------------

function bindTabs(group) {
  const tabs = [...group.querySelectorAll('[role="tab"]')];
  function select(index) {
    tabs.forEach((tab, position) => {
      const active = position === index;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      $(tab.getAttribute("aria-controls")).classList.toggle("hidden", !active);
    });
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => select(index));
    tab.addEventListener("keydown", (event) => {
      const target = {
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1,
      }[event.key];
      if (target === undefined) return;
      event.preventDefault();
      select(target);
      tabs[target].focus();
    });
  });
}

function init() {
  $("save-secrets").addEventListener("click", saveSecrets);
  $("apply-settings").addEventListener("click", () => applySettings(false));
  $("save-settings").addEventListener("click", () => applySettings(true));
  $("run-button").addEventListener("click", startRun);
  $("stop-button").addEventListener("click", stopRun);
  $("preview").addEventListener("close", () => $("preview-screen").replaceChildren());
  document.querySelectorAll("[data-tabs]").forEach(bindTabs);
  const topbar = document.querySelector(".topbar");
  const resize = new ResizeObserver((entries) => {
    for (const { target } of entries) {
      if (target === topbar) {
        document.documentElement.style.setProperty("--header-offset", `${topbar.offsetHeight + 12}px`);
      } else {
        fitScreen(target);
      }
    }
  });
  resize.observe(topbar);
  resize.observe($("screen"));
  resize.observe($("preview-screen"));

  refreshState()
    .then((state) => {
      $("remember").checked = state.keyring.available && state.secrets.some((secret) => secret.remembered);
      connectEvents();
    })
    .catch((error) => {
      if (!locked) showBanner(error.message, "bad");
    });
}

init();
