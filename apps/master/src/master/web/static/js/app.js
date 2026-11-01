// Small progressive enhancements. Every page works without this file.
const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
const status = document.getElementById("status");

// HTMX requests carry the CSRF token in a header (the server checks it).
document.body.addEventListener("htmx:configRequest", (event) => {
  if (csrf) event.detail.headers["X-CSRF-Token"] = csrf;
});

// HTMX does not swap error responses by default: say something instead of failing silently.
document.body.addEventListener("htmx:responseError", (event) => {
  const id = event.detail.xhr.getResponseHeader("X-Request-ID");
  if (status) status.textContent = `That did not work. Reload and try again${id ? ` (reference ${id})` : ""}.`;
});
document.body.addEventListener("htmx:sendError", () => {
  if (status) status.textContent = "Could not reach the server. Check the connection and try again.";
});

// Plain forms: disable the submit button while the request is in flight (no double submit).
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || form.hasAttribute("hx-post")) return;
  for (const button of form.querySelectorAll('button[type="submit"]')) {
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    if (button.dataset.busyLabel) {
      button.dataset.idleLabel = button.textContent;
      button.textContent = button.dataset.busyLabel;
      if (status) status.textContent = button.dataset.busyLabel;
    }
  }
});
// Re-enable if the page comes back from the browser's back/forward cache.
window.addEventListener("pageshow", () => {
  for (const button of document.querySelectorAll('button[aria-busy="true"]')) {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    if (button.dataset.idleLabel) button.textContent = button.dataset.idleLabel;
  }
});

// Panels the proctor folds stay folded: every action reloads the page.
for (const panel of document.querySelectorAll("details[data-remember]")) {
  const key = `momtahan:fold:${panel.dataset.remember}`;
  try {
    const saved = localStorage.getItem(key);
    if (saved !== null) panel.open = saved === "open";
  } catch {
    // storage blocked: the panel keeps its default
  }
  panel.addEventListener("toggle", () => {
    try {
      localStorage.setItem(key, panel.open ? "open" : "closed");
    } catch {
      // storage blocked: nothing to remember
    }
  });
}
