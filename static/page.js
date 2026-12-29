// Loaded in the head, so the chosen colours are there before the page is drawn.
const page = document.documentElement;
try { page.dataset.theme = localStorage.getItem("theme") || "light"; } catch { page.dataset.theme = "light"; }

// Press: hold the pressed look for a moment, or a quick click would end before it is seen.
const HOLD = 130;
document.addEventListener("pointerdown", event => {
  const button = event.target.closest("button, .button");
  if (!button || event.button) return;
  const start = performance.now();
  button.classList.add("pressed");
  const release = () => {
    setTimeout(() => button.classList.remove("pressed"), Math.max(0, HOLD - (performance.now() - start)));
    for (const name of ["pointerup", "pointercancel", "dragend"]) removeEventListener(name, release);
  };
  for (const name of ["pointerup", "pointercancel", "dragend"]) addEventListener(name, release);
});

// The profile page has several forms. Sending one would lose unsaved edits in the others, so ask first.
const PARTS = "form[data-part]";
document.addEventListener("input", event => event.target.closest(PARTS)?.setAttribute("data-changed", ""));
document.addEventListener("submit", event => {
  const lost = [...document.querySelectorAll(PARTS + "[data-changed]")].filter(form => form !== event.target);
  const names = lost.map(form => form.dataset.part).join(", ");
  if (lost.length && !confirm(`Not saved yet: ${names}. Continue and lose those edits?`)) event.preventDefault();
});

// A form that takes a while shows a spinner in its button.
document.addEventListener("submit", event => {
  const button = event.submitter;
  if (button) setTimeout(() => event.defaultPrevented || button.classList.add("busy"), 250);
});
addEventListener("pageshow", () => document.querySelectorAll(".busy, .pressed").forEach(b => b.classList.remove("busy", "pressed")));

function switchTheme() {
  page.dataset.theme = page.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem("theme", page.dataset.theme); } catch { /* it lasts for this page only */ }
}

document.addEventListener("click", event => {
  if (event.target.closest("[data-switch]")) {
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (document.startViewTransition && !still) {
      page.classList.add("theme");
      document.startViewTransition(switchTheme).finished.finally(() => page.classList.remove("theme"));
    } else switchTheme();
  }
  const menu = event.target.closest("[data-menu]");
  const nav = document.querySelector("nav");
  if (menu) menu.setAttribute("aria-expanded", nav.classList.toggle("open"));
});

// A list that filters the page as soon as I choose something.
document.addEventListener("change", event => event.target.matches("[data-send]") && event.target.form.requestSubmit());
