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
const MODEL_LABELS = {
  "claude-sonnet-5-5": "Claude Sonnet 5.5",
  "claude-haiku-5-5": "Claude Haiku 5.5",
  "claude-opus-5-5": "Claude Opus 5.5",
  "claude-fable-5-2": "Claude Fable 5.2",
};
const CUSTOM_CHOICE = "__custom__";
const CUSTOM_LABELS = {
  BOT_MODEL: ["Enter a model ID…", "Claude model ID"],
  APP_PACKAGE: ["Enter a package ID…", "Android package ID"],
  ADB_PATH: ["Use a custom path…", "ADB executable path"],
};
const STEP_TITLES = new Map([
  ["tap_coordinates", "Tap"],
  ["swipe", "Swipe"],
  ["type_text", "Type text"],
  ["press_key", "Press key"],
  ["clear_field", "Clear field"],
  ["finish_task", "Finish task"],
  ["report_blocked", "Report blocker"],
]);

const themeRoot = document.documentElement;
const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
const themeKey = "vizz-theme";

// Read the saved choice before the stylesheet and first paint.
try {
  const savedTheme = localStorage.getItem(themeKey);
  if (savedTheme === "light" || savedTheme === "dark") themeRoot.dataset.theme = savedTheme;
} catch {
  // The system theme still works when browser storage is unavailable.
}

function bindThemeToggle() {
  const button = $("theme-toggle");
  function updateButton() {
    const active = themeRoot.dataset.theme ?? (systemTheme.matches ? "dark" : "light");
    const next = active === "dark" ? "light" : "dark";
    const label = `Switch to ${next} theme`;
    button.dataset.nextTheme = next;
    button.setAttribute("aria-label", label);
    button.title = label;
  }
  button.addEventListener("click", () => {
    const theme = button.dataset.nextTheme;
    themeRoot.dataset.theme = theme;
    try {
      localStorage.setItem(themeKey, theme);
    } catch {
      // The choice still applies on this page.
    }
    updateButton();
  });
  systemTheme.addEventListener("change", updateButton);
  updateButton();
}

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
let appliedSettings = "";
let settingsRequestPending = false;
const run = { id: 0, frame: null, steps: [], selectedStep: null };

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
  if (locked) return;
  locked = true;
  $("preview").close();
  $("locked").showModal();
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
    const id = `secret-${secret.name}`;
    const input = el("input", {
      type: "password",
      id,
      autocomplete: "new-password",
      spellcheck: false,
      "aria-describedby": `${id}-status ${id}-help`,
      dataset: { name: secret.name },
    });
    const show = el("button", {
      type: "button", class: "ghost small", textContent: "Show", "aria-label": `Show ${secret.label}`,
    });
    show.addEventListener("click", () => {
      const hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      show.textContent = hidden ? "Hide" : "Show";
      show.setAttribute("aria-label", `${show.textContent} ${secret.label}`);
    });
    const forget = el("button", {
      type: "button",
      class: "ghost small",
      textContent: "Forget",
      "aria-label": `Forget ${secret.label}`,
      disabled: !secret.set && !secret.remembered,
    });
    forget.addEventListener("click", () => forgetSecret(secret));

    box.append(el("div", { class: "secret" },
      el("div", { class: "secret-head" },
        el("label", { htmlFor: input.id, title: secret.name, textContent: secret.label }),
        el("span", { id: `${id}-status`, class: secret.set ? "badge set" : "badge", textContent: secretBadge(secret) })),
      el("div", { class: "secret-row" }, input, show, forget),
      el("div", { id: `${id}-help`, class: "field-help", textContent: secret.help })));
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
    const collapsible = group === "Advanced" || group === "Model options";
    const container = collapsible
      ? el("details", { class: "group", dataset: { group }, open: expandedGroups.has(group) },
        el("summary", {}, group === "Advanced" ? "Advanced settings" : group,
          el("span", { class: "disclosure-icon", "aria-hidden": "true" })))
      : el("div", { class: "group" });
    for (const field of fields) container.append(renderField(field));
    box.append(container);
  }
  const skill = $("field-TASK_SKILL");
  const task = $("field-TASK_GOAL");
  const appPackage = $("field-APP_PACKAGE");
  const packageId = $("field-APP_PACKAGE-custom");
  const packageHelp = $("field-APP_PACKAGE-help");
  const hints = {
    custom: "Leave blank to sign in.",
    login: "Optionally describe the screen that confirms sign-in.",
    "open-screen": "Name the screen to open, for example Notifications.",
    search: "Enter the search query and any result you expect.",
  };
  const updateTaskHint = () => {
    const required = skill.value === "open-screen" || skill.value === "search";
    $("field-TASK_GOAL-help").textContent = hints[skill.value] || hints.custom;
    task.placeholder = skill.value === "custom" ? "Example: Open the Profile screen." : "";
    task.setAttribute("aria-required", String(required));
    $("goal-required").classList.toggle("hidden", !required);
    appPackage.required = skill.value === "custom" || skill.value === "login";
    packageId.required = appPackage.required;
    packageHelp.hidden = !appPackage.required;
    appPackage.setAttribute("aria-describedby", appPackage.required ? `${packageHelp.id} package-status` : "package-status");
    if (appPackage.required) packageId.setAttribute("aria-describedby", packageHelp.id);
    else packageId.removeAttribute("aria-describedby");
    $("app-package-required").classList.toggle("hidden", !appPackage.required);
  };
  skill.addEventListener("change", updateTaskHint);
  updateTaskHint();
  $("env-file").textContent = state.env_file;
  appliedSettings = JSON.stringify(collectSettings());
  updateApplyButton();
  bindDeviceDiscovery();
}

function renderField(field) {
  const id = `field-${field.name}`;
  const showDefault = ["number", "text"].includes(field.kind) && !field.value && field.default;
  const hint = field.help || (showDefault ? `Default is ${field.default}.` : "");
  const help = hint || field.name === "TASK_GOAL"
    ? el("div", { id: `${id}-help`, class: "field-help", textContent: hint })
    : null;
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
      control = el("textarea", { id, rows: 2, value: field.value, dataset: data });
      break;
    case "number":
      control = el("input", { id, type: "text", inputMode: "decimal", value: field.value, dataset: data });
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
      wrapper = el("div", { class: "select-control" }, control);
      break;
    }
    case "choice": {
      control = el("select", { id, dataset: data });
      wrapper = renderChoice(control, field);
      break;
    }
    case "device": {
      control = el("select", { id, dataset: data });
      fillDevices(control, [], field.value);
      const refresh = el("button", {
        id: "refresh-devices", type: "button", class: "quiet small", textContent: "Refresh",
        "aria-label": "Refresh devices",
      });
      const status = el("p", { id: "device-status", class: "field-help device-status", role: "status" });
      control.setAttribute("aria-describedby", status.id);
      wrapper = el("div", {},
        el("div", { class: "device-row" }, el("div", { class: "select-control" }, control), refresh),
        status);
      break;
    }
    default:
      control = el("input", { id, type: "text", value: field.value, spellcheck: false, dataset: data });
  }
  if (help) control.setAttribute("aria-describedby", help.id);
  if (field.kind === "bool") return el("div", { class: "field bool" }, wrapper, help);
  const requiredId = { TASK_GOAL: "goal-required", APP_PACKAGE: "app-package-required" }[field.name];
  const required = requiredId
    ? el("span", { id: requiredId, class: "field-required hidden", "aria-hidden": "true", textContent: "*" })
    : null;
  return el("div", { class: "field" },
    el("label", { htmlFor: id, title: field.name }, field.label, required), wrapper || control, help);
}

function renderChoice(select, field) {
  const [customLabel, inputLabel] = CUSTOM_LABELS[field.name];
  const value = field.value.trim() || field.default;
  const isPackage = field.name === "APP_PACKAGE";
  if (isPackage) {
    select.append(el("option", { value: "", textContent: "Choose an installed app" }));
    if (value) select.append(el("option", { value, textContent: value }));
  } else {
    for (const option of new Set([field.default, ...field.options])) {
      const label = field.name === "ADB_PATH" ? "Find adb on PATH" : MODEL_LABELS[option] || option;
      select.append(el("option", {
        value: option, textContent: option === field.default ? `${label} (default)` : label,
      }));
    }
  }
  select.value = value;
  const useCustom = select.selectedIndex < 0;
  select.append(el("option", { value: CUSTOM_CHOICE, textContent: customLabel }));
  if (useCustom) select.value = CUSTOM_CHOICE;

  const input = el("input", {
    id: `${select.id}-custom`, type: "text", spellcheck: false,
    value: useCustom ? field.value : "", disabled: !useCustom,
  });
  const custom = el("div", { class: "custom-setting", hidden: !useCustom },
    el("label", { htmlFor: input.id, textContent: inputLabel }), input);
  select.addEventListener("change", () => {
    custom.hidden = select.value !== CUSTOM_CHOICE;
    input.disabled = custom.hidden;
    if (!custom.hidden) input.focus();
  });
  return el("div", {}, el("div", { class: "select-control" }, select), custom,
    isPackage ? el("p", { id: "package-status", class: "field-help", role: "status" }) : null);
}

function settingInput(control) {
  return control.dataset.kind === "choice" && control.value === CUSTOM_CHOICE
    ? $(`${control.id}-custom`) : control;
}

function collectSettings() {
  const values = {};
  for (const control of document.querySelectorAll("#settings [data-name]")) {
    const { name, kind, original, default: fallback } = control.dataset;
    let value = kind === "bool" ? (control.checked ? "true" : "false") : settingInput(control).value;
    // A field left at its default stays unset, so .env does not fill up with defaults.
    if (original === "" && (kind === "bool" || kind === "select")) {
      const same = kind === "bool" ? isTrue(value) === isTrue(fallback) : value.toLowerCase() === fallback.toLowerCase();
      if (same) value = "";
    }
    if (original === "" && kind === "choice" && value === fallback) value = "";
    values[name] = value;
  }
  return values;
}

async function applySettings(save, showConfirmation = true) {
  const values = collectSettings();
  settingsRequestPending = true;
  updateButtons();
  try {
    const data = await api("/api/settings", { values, save });
    renderSettings(data.state);
    say("settings-msg", showConfirmation ? (save ? "Saved to .env" : "Applied") : "", "ok");
    return true;
  } catch (error) {
    say("settings-msg", error.message, "bad");
    return false;
  } finally {
    settingsRequestPending = false;
    updateButtons();
  }
}

function updateApplyButton() {
  $("apply-settings").disabled = $("save-settings").disabled
    || !appliedSettings || JSON.stringify(collectSettings()) === appliedSettings;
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

function fillPackages(select, packages) {
  const current = select.value;
  const empty = select.options[0];
  const manual = select.options[select.options.length - 1];
  const options = packages.map((value) => el("option", { value, textContent: value }));
  if (current && current !== CUSTOM_CHOICE && !packages.includes(current)) {
    options.push(el("option", { value: current, textContent: `${current} (not listed)` }));
  }
  select.replaceChildren(empty, ...options, manual);
  select.value = current;
}

function bindDeviceDiscovery() {
  const select = $("field-ADB_SERIAL");
  const refresh = $("refresh-devices");
  const status = $("device-status");
  const packages = $("field-APP_PACKAGE");
  const packageStatus = $("package-status");
  let devices = [];
  let packageRequest = 0;

  async function loadPackages() {
    const request = ++packageRequest;
    const device = select.value
      ? devices.find(({ serial }) => serial === select.value)
      : devices.length === 1 ? devices[0] : null;
    fillPackages(packages, []);
    if (device?.state !== "device") {
      packageStatus.textContent = devices.some(({ state }) => state === "device")
        ? "Select a ready device to see its apps."
        : "Connect an Android device to see its apps.";
      return;
    }
    packageStatus.textContent = "Loading installed apps…";
    try {
      const data = await api(`/api/packages?${new URLSearchParams({ serial: device.serial })}`);
      if (request !== packageRequest || !packages.isConnected) return;
      if (data.error) throw new Error(data.error);
      fillPackages(packages, data.packages);
      packageStatus.textContent = data.packages.length ? "" : "No installed apps found.";
    } catch (error) {
      if (request !== packageRequest || !packages.isConnected || locked) return;
      packageStatus.textContent = `App list unavailable. ${error.message}`;
    }
  }

  async function loadDevices() {
    if (refresh.getAttribute("aria-disabled") === "true") return;
    refresh.setAttribute("aria-disabled", "true");
    status.className = "field-help device-status";
    status.textContent = "Checking for devices…";
    try {
      const data = await api("/api/devices");
      if (data.error) throw new Error(data.error);
      devices = data.devices;
      fillDevices(select, devices, select.value);
      const ready = devices.filter((device) => device.state === "device").length;
      status.classList.add(ready ? "ok" : "warn");
      if (ready) status.textContent = ready === 1 ? "1 device ready" : `${ready} devices ready`;
      else status.textContent = devices.length ? "No devices ready. Check USB debugging." : "No Android devices found.";
    } catch (error) {
      devices = [];
      fillDevices(select, devices, select.value);
      if (!locked) {
        status.classList.add("warn");
        status.textContent = `Device check failed. ${error.message}`;
      }
    } finally {
      refresh.removeAttribute("aria-disabled");
    }
    if (select.isConnected && !locked) loadPackages();
  }

  refresh.addEventListener("click", loadDevices);
  select.addEventListener("change", loadPackages);
  loadDevices();
}

// --- Run control ----------------------------------------------------------------------------

// The status shown always comes from the event stream, which is ordered. A POST's own answer
// can arrive after a newer status event (a stop that finishes at once), so it is not applied.

let runRequestPending = false;

async function startRun(demo) {
  runRequestPending = true;
  updateButtons();
  try {
    if (!demo) {
      const appPackage = $("field-APP_PACKAGE");
      const input = settingInput(appPackage);
      if (appPackage.required && !input.value.trim()) {
        $("settings-tab").click();
        say("settings-msg", "Choose a target app before starting this skill.", "bad");
        input.focus();
        return;
      }
      if (!(await applySettings(false, false))) {
        $("settings-tab").click();
        $("settings-tab").focus();
        return;
      }
    }
    await api(demo ? "/api/demo" : "/api/run", {});
    if (window.matchMedia("(max-width: 760px)").matches) {
      const monitor = $("monitor");
      monitor.focus({ preventScroll: true });
      monitor.scrollIntoView({ block: "start" });
    }
  } catch (error) {
    if (!locked) {
      showBanner(error.message);
      $("banner").focus();
    }
  } finally {
    runRequestPending = false;
    updateButtons();
  }
}

async function stopRun() {
  runRequestPending = true;
  updateButtons();
  try {
    await api("/api/stop", {});
  } catch (error) {
    if (!locked) showBanner(error.message);
  } finally {
    runRequestPending = false;
    updateButtons();
  }
}

function showBanner(text) {
  const banner = $("banner");
  banner.textContent = text;
  banner.classList.remove("hidden");
}

function hideBanner() {
  $("banner").classList.add("hidden");
}

function applyStatus({ status, report, demo, run_id: runId }) {
  if (runId !== run.id) {
    resetRunView();
    run.id = runId;
  }
  lastStatus = status;

  const pill = $("status-pill");
  let label = { idle: "Idle", running: "Running", stopping: "Stopping…" }[status] || status;
  let look = status;
  if (demo && status === "running") label = "Playing demo";
  if (status === "finished" && report) {
    if (report.stopped) [label, look] = ["Stopped", "idle"];
    else if (report.success) [label, look] = [demo ? "Demo complete" : "Success", "success"];
    else [label, look] = ["Failed", "failed"];
    const summary = $("run-report");
    summary.textContent = report.message;
    summary.dataset.outcome = look;
  } else if (status === "running") {
    hideBanner();
  }
  const awaitingScreen = status === "running";
  $("demo-context").classList.toggle("hidden", !demo);
  $("screen-empty-title").textContent = awaitingScreen
    ? (demo ? "Loading demo" : "Waiting for a screenshot")
    : "No screenshot yet";
  $("screen-empty-note").textContent = awaitingScreen
    ? (demo ? "" : "The screen will appear when the device sends its first frame.")
    : "Run a task or try the demo.";
  $("status-label").textContent = label;
  pill.dataset.status = look;
  updateStepCounts();
  updateButtons();
}

function setOffline() {
  offline = true;
  const pill = $("status-pill");
  $("status-label").textContent = "Offline";
  pill.dataset.status = "offline";
  updateButtons();
}

function updateButtons() {
  const busy = lastStatus === "running" || lastStatus === "stopping";
  const control = $("run-control");
  control.textContent = busy ? "Stop" : "Run";
  control.dataset.action = busy ? "stop" : "run";
  control.classList.toggle("primary", !busy);
  control.title = busy ? "" : "Applies current settings and runs";
  const requestPending = runRequestPending || settingsRequestPending;
  control.setAttribute("aria-disabled", String(locked || offline || requestPending || lastStatus === "stopping"));
  $("demo-button").disabled = locked || offline || busy || requestPending;
  $("save-secrets").disabled = locked || offline || busy || requestPending;
  $("save-settings").disabled = locked || offline || busy || requestPending;
  $("settings").inert = settingsRequestPending;
  updateApplyButton();
}

// --- Live view ------------------------------------------------------------------------------

function renderShot(frame, alt) {
  const shot = el("div", { class: "shot" },
    el("img", { src: frame.image, width: frame.width, height: frame.height, alt }));
  frame.points.forEach(([x, y], index) => {
    const marker = el("div", { class: index === 0 ? "marker" : "marker end", "aria-hidden": "true" });
    marker.style.left = `${((x + 0.5) / frame.width) * 100}%`;
    marker.style.top = `${((y + 0.5) / frame.height) * 100}%`;
    shot.append(marker);
  });
  return shot;
}

function stepThumbnail(frame, number) {
  const button = el("button", {
    type: "button", class: "shot-thumb", "aria-label": `View screenshot for step ${number}`, "aria-haspopup": "dialog",
  }, renderShot(frame, ""));
  button.addEventListener("click", () => openPreview(`Step ${number} screenshot`, frame));
  return button;
}

function openPreview(title, frame) {
  $("preview-heading").textContent = title;
  const box = $("preview-screen");
  box.replaceChildren(renderShot(frame, title));
  $("preview").showModal();
  fitScreen(box);
}

function viewedFrame() {
  return run.selectedStep ? run.selectedStep.frame : run.frame;
}

function viewedScreenshotTitle() {
  return run.selectedStep ? `Step ${run.selectedStep.action.step} screenshot` : "Device screenshot";
}

function showMainScreen() {
  const frame = viewedFrame();
  const box = $("screen");
  $("screen-empty").classList.toggle("hidden", Boolean(frame || run.selectedStep));
  $("step-screen-empty").classList.toggle("hidden", Boolean(frame) || !run.selectedStep);
  $("expand-screen").classList.toggle("hidden", !frame);
  $("coordinate-tools").classList.toggle("hidden", !frame);
  box.querySelector(".shot")?.remove();
  showCoordinates();
  if (!frame) return;
  box.append(renderShot(frame, viewedScreenshotTitle()));
  fitScreen(box);
}

function showCoordinates() {
  const frame = viewedFrame();
  const readout = $("coordinate-readout");
  const show = frame && $("inspect-coordinates").getAttribute("aria-pressed") === "true";
  readout.classList.toggle("hidden", !show);
  if (!frame) return;

  const deviceSpace = $("coordinate-space").value === "device";
  const [width, height] = deviceSpace ? frame.device : [frame.width, frame.height];
  $("screen-size").textContent = `${width}×${height}`;
  if (!show) return;

  const labels = frame.points.map(([x, y], index) => {
    // Display the same device pixel as ScreenFrame.to_device; the marker stays in model space.
    const px = deviceSpace ? Math.min(Math.floor((x + 0.5) * width / frame.width), width - 1) : x;
    const py = deviceSpace ? Math.min(Math.floor((y + 0.5) * height / frame.height), height - 1) : y;
    const label = frame.points.length === 1 ? "Tap" : index === 0 ? "Start" : "End";
    return `${label} ${px}, ${py}`;
  });
  const text = labels.join(" · ") || "No action coordinates for this frame.";
  if (readout.textContent !== text) readout.textContent = text;
}

function neighboringStep(offset) {
  const index = run.selectedStep ? run.steps.indexOf(run.selectedStep) : run.steps.length;
  return run.steps[index + offset];
}

function updateStepNavigation() {
  const last = run.steps.at(-1);
  const position = $("step-position");
  const step = run.selectedStep ?? last;
  const text = step ? `Step ${step.action.step} / ${last.action.step}` : "No steps yet";
  if (position.textContent !== text) position.textContent = text;
  $("previous-step").disabled = !neighboringStep(-1);
  $("next-step").disabled = !neighboringStep(1);
  $("back-to-live").disabled = !run.selectedStep;
}

function updateStepCounts() {
  const count = run.steps.at(-1)?.action.step ?? 0;
  const status = $("status-count");
  const text = count || lastStatus === "running" ? `· ${count} ${count === 1 ? "step" : "steps"}` : "";
  if (status.textContent !== text) status.textContent = text;
  $("steps-count").textContent = String(count);
  updateStepNavigation();
}

function selectStep(step) {
  run.selectedStep?.button.setAttribute("aria-pressed", "false");
  run.selectedStep = step;
  step?.button.setAttribute("aria-pressed", "true");
  updateStepNavigation();
  showMainScreen();
}

function revealScreen() {
  const { top, bottom } = $("screen").getBoundingClientRect();
  const headerBottom = document.querySelector(".topbar").getBoundingClientRect().bottom;
  if (top < Math.max(0, headerBottom) || bottom > window.innerHeight) {
    const monitor = $("monitor");
    monitor.focus({ preventScroll: true });
    monitor.scrollIntoView({ block: "start" });
  }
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

function keepScrolledDown(container, append, follow = true) {
  const atBottom = follow && container.scrollHeight - container.scrollTop - container.clientHeight < 40;
  append();
  if (atBottom) container.scrollTop = container.scrollHeight;
}

function resetRunView() {
  run.frame = null;
  run.steps = [];
  run.selectedStep = null;
  $("steps").replaceChildren();
  $("steps-empty").classList.remove("hidden");
  $("run-report").textContent = "";
  showMainScreen();
}

function appendStep(action, frame) {
  const numberId = `step-${action.step}-number`;
  const titleId = `step-${action.step}-title`;
  const actionId = `step-${action.step}-action`;
  const result = el("span", { class: "step-result", id: `step-${action.step}-result`, hidden: true });
  const actionName = action.action.split("(", 1)[0];
  const heading = el("span", { class: "step-heading" },
    el("span", { class: "step-title", id: titleId, textContent: STEP_TITLES.get(actionName) ?? "Action" }),
    el("span", { class: "step-number mono", id: numberId, textContent: `Step ${action.step}` }));
  const command = el("code", { class: "step-action mono", id: actionId, textContent: action.action });
  const note = action.note
    ? el("span", { class: "step-note", id: `step-${action.step}-note`, textContent: action.note })
    : null;
  const button = el("button", {
    type: "button", class: "step-select", "aria-controls": "monitor", "aria-pressed": "false",
    "aria-labelledby": `${numberId} ${titleId}`,
    "aria-describedby": note ? `${actionId} ${note.id} ${result.id}` : `${actionId} ${result.id}`,
  }, heading, command, note, result);
  const step = { action, frame, button, result };
  button.addEventListener("click", () => {
    selectStep(run.selectedStep === step ? null : step);
    revealScreen();
  });
  const thumbnail = frame ? stepThumbnail(frame, action.step) : null;
  const item = el("li", { class: "step" }, button, thumbnail);
  keepScrolledDown($("tab-steps"), () => $("steps").append(item), !run.selectedStep);
  run.steps.push(step);
  updateStepCounts();
  $("steps-empty").classList.add("hidden");
}

const handlers = {
  status(message) {
    offline = false;
    applyStatus(message);
  },
  screen(message) {
    run.frame = { ...message, points: [] };
    if (!run.selectedStep) showMainScreen();
  },
  action(message) {
    const lastNumber = run.steps.at(-1)?.action.step ?? 0;
    if (message.step < lastNumber) return;

    // Keep the frame stored for each step intact when subsequent events update the live view.
    const current = run.frame;
    const frame = current && (current.step === undefined || current.step === message.step)
      ? { ...current, step: message.step, points: message.points }
      : null;
    if (frame) run.frame = frame;
    else if (current?.points.length) run.frame = { ...current, points: [] };
    if (message.step > lastNumber) appendStep(message, frame); // the latest action can replay on reconnect
    if (!run.selectedStep) showMainScreen();
  },
  result(message) {
    const step = run.steps.at(-1);
    if (!step || !step.result.hidden || message.step !== step.action.step) return;
    keepScrolledDown($("tab-steps"), () => {
      step.result.classList.toggle("bad", message.is_error);
      step.result.textContent = message.summary;
      step.result.hidden = false;
    }, !run.selectedStep);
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
  applyStatus(state);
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
  bindThemeToggle();
  $("save-secrets").addEventListener("click", saveSecrets);
  $("apply-settings").addEventListener("click", () => applySettings(false));
  $("save-settings").addEventListener("click", () => applySettings(true));
  $("settings").addEventListener("input", updateApplyButton);
  $("settings").addEventListener("change", updateApplyButton);
  const runControl = $("run-control");
  runControl.addEventListener("click", () => {
    if (runControl.getAttribute("aria-disabled") === "true") return;
    if (lastStatus === "running") stopRun();
    else startRun(false);
  });
  $("demo-button").addEventListener("click", () => startRun(true));
  $("expand-screen").addEventListener("click", () => {
    const frame = viewedFrame();
    if (frame) openPreview(viewedScreenshotTitle(), frame);
  });
  $("coordinate-space").addEventListener("change", showCoordinates);
  $("inspect-coordinates").addEventListener("click", (event) => {
    const control = event.currentTarget;
    control.setAttribute("aria-pressed", String(control.getAttribute("aria-pressed") !== "true"));
    showCoordinates();
  });
  for (const [id, offset] of [["previous-step", -1], ["next-step", 1]]) {
    $(id).addEventListener("click", () => {
      const step = neighboringStep(offset);
      if (step) selectStep(step);
    });
  }
  $("back-to-live").addEventListener("click", () => {
    selectStep(null);
    $("monitor").focus({ preventScroll: true });
  });
  $("close-preview").addEventListener("click", () => $("preview").close());
  $("preview").addEventListener("close", () => $("preview-screen").replaceChildren());
  $("locked").addEventListener("cancel", (event) => event.preventDefault());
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
      if (!locked) showBanner(error.message);
    });
}

document.addEventListener("DOMContentLoaded", init);
