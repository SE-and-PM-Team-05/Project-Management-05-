// Loading indicator for the check form (SCRUM-100): a check from the web form has no time limit for GISA, so a
// large builder can take a while. After submit the button is disabled, which also stops a second check from a
// double click, and the "checking" message is shown until the result page loads.
document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("check-form");
  const running = document.getElementById("check-running");
  if (!form || !running) return;
  form.addEventListener("submit", () => {
    const button = form.querySelector('button[type="submit"]');
    // Disabled after the browser has taken the form's values, so the submit itself still goes through.
    setTimeout(() => {
      if (button) button.disabled = true;
    }, 0);
    form.setAttribute("aria-busy", "true");
    running.hidden = false;
  });
  // Back from the result page (restored from the back/forward cache): the form is usable again.
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = false;
    form.removeAttribute("aria-busy");
    running.hidden = true;
  });
});
