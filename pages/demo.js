"use strict";

const playback = document.getElementById("playback");
const previous = document.getElementById("previous-step");
const next = document.getElementById("next-step");
const screen = document.getElementById("screen");
const timeline = document.getElementById("timeline");
const stepList = document.getElementById("steps");
const position = document.getElementById("step-position");
const status = document.getElementById("playback-status");

const actionLabels = {
  tap_coordinates: "Tap",
  type_text: "Type text",
  press_key: "Press key",
  clear_field: "Clear field",
  swipe: "Swipe",
  finish_task: "Finish task",
  report_blocked: "Report blocker",
};

function stepText(tag, className, text) {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

async function loadDemo() {
  const response = await fetch("./assets/demo.json");
  if (!response.ok) throw new Error("Recording unavailable.");
  const { steps, seconds } = await response.json();
  if (!steps.length) throw new Error("Recording is empty.");
  const frames = await Promise.all(steps.map(async (step, index) => {
    const image = new Image();
    image.alt = `Android screen for step ${index + 1}. ${step.note}`;
    image.src = `./assets/demo-${index + 1}.png`;
    await image.decode();

    const frame = document.createElement("div");
    frame.className = "shot";
    frame.style.setProperty("--frame-ratio", image.naturalWidth / image.naturalHeight);
    frame.append(image);
    // Recorded points refer to the screenshot seen by the model.
    const scale = Math.min(1, 960 / Math.max(image.naturalWidth, image.naturalHeight));
    const width = Math.max(1, Math.floor(image.naturalWidth * scale));
    const height = Math.max(1, Math.floor(image.naturalHeight * scale));
    step.points.forEach(([x, y], point) => {
      const marker = document.createElement("span");
      marker.className = point === 0 ? "marker" : "marker end";
      marker.setAttribute("aria-hidden", "true");
      marker.style.left = `${((x + 0.5) / width) * 100}%`;
      marker.style.top = `${((y + 0.5) / height) * 100}%`;
      frame.append(marker);
    });
    return frame;
  }));
  bindPlayback(steps, frames, seconds);
}

function bindPlayback(steps, frames, seconds) {
  let current = 0;
  let timer = null;

  const buttons = steps.map((step, index) => {
    const label = actionLabels[step.action.split("(", 1)[0]] ?? "Action";
    const heading = stepText("span", "step-heading", "");
    heading.append(
      stepText("span", "step-title", label),
      stepText("span", "step-number mono", `Step ${index + 1}`),
    );
    const button = document.createElement("button");
    button.type = "button";
    button.className = "step-select";
    button.setAttribute("aria-label", `Step ${index + 1}: ${label}`);
    button.setAttribute("aria-controls", "screen");
    const details = [
      stepText("code", "step-action mono", step.action),
      stepText("span", "step-note", step.note),
    ];
    if (step.result) details.push(stepText("span", "step-result", step.result));
    details.forEach((detail, part) => { detail.id = `step-${index + 1}-detail-${part}`; });
    button.setAttribute("aria-describedby", details.map((detail) => detail.id).join(" "));
    button.append(heading, ...details);
    const row = document.createElement("li");
    row.className = "step";
    row.append(button);
    stepList.append(row);
    button.addEventListener("click", () => {
      inspect(index);
      screen.scrollIntoView({ block: "nearest" });
    });
    return button;
  });

  function showStep(index) {
    current = index;
    screen.replaceChildren(frames[index]);
    position.textContent = `Step ${index + 1} of ${steps.length}`;
    previous.disabled = index === 0;
    next.disabled = index === steps.length - 1;
    buttons.forEach((button, step) => button.setAttribute("aria-pressed", step === index));

    const selected = buttons[index].getBoundingClientRect();
    const visible = timeline.getBoundingClientRect();
    const scrollUp = Math.min(0, selected.top - visible.top);
    const scrollDown = Math.max(0, selected.bottom - visible.bottom);
    timeline.scrollTop += scrollUp || scrollDown;
  }

  function stop(message) {
    clearInterval(timer);
    timer = null;
    playback.textContent = current === steps.length - 1 ? "Replay demo" : "Play demo";
    status.textContent = message;
  }

  function inspect(index) {
    showStep(index);
    stop("");
  }

  playback.addEventListener("click", () => {
    if (timer !== null) {
      stop("Paused");
      return;
    }

    if (current === steps.length - 1) showStep(0);
    playback.textContent = "Pause";
    status.textContent = "Playing recording";
    timer = setInterval(() => {
      if (current === steps.length - 1) {
        stop("Demo complete");
      } else {
        showStep(current + 1);
      }
    }, seconds * 1000 / steps.length);
  });

  previous.addEventListener("click", () => inspect(current - 1));
  next.addEventListener("click", () => inspect(current + 1));
  document.getElementById("recording-duration").textContent = `Android 16 · ${seconds} s`;
  showStep(0);
  playback.disabled = false;
}

loadDemo().catch(() => {
  document.getElementById("load-status").textContent = "Could not load the recording. Reload the page to try again.";
});
