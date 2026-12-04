// Page behaviour that used to sit in inline onclick="…" attributes. It lives in this file so the
// Content-Security-Policy can forbid inline scripts (REQ-SEC-008, docs/security/owasp-top-10.md, A05).
//   data-confirm="Question?"  on a submit button: asks first and cancels the submit on "Cancel"
//   data-print                on a link: opens the print dialog
//   data-select-on-click      on an input: selects its text, e.g. a new API token to copy
document.addEventListener("click", (event) => {
  const element = event.target.closest("[data-confirm], [data-print], [data-select-on-click]");
  if (!element) {
    return;
  }
  if (element.hasAttribute("data-print")) {
    event.preventDefault();
    window.print();
  } else if (element.hasAttribute("data-select-on-click")) {
    element.select();
  } else if (!window.confirm(element.dataset.confirm)) {
    event.preventDefault();
  }
});
