/* "Generating..." state for the step 6 buttons (interview questions, resume tips).
   The AI call runs inside the request and can take up to about 30 seconds, so after the click the
   button is disabled and says so. The server still decides everything: this only stops a second
   click. Plain JavaScript, no framework. */
(function () {
  "use strict";

  function reset(form) {
    var button = form.querySelector("button[type=submit]");
    form.removeAttribute("data-busy");
    if (button) {
      if (button.dataset.label) { button.textContent = button.dataset.label; }
      button.disabled = false;
      button.removeAttribute("aria-busy");
    }
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.matches || !form.matches("form[data-busy-form]")) { return; }
    if (form.getAttribute("data-busy") === "1") {  // already sent: ignore a second submit
      event.preventDefault();
      return;
    }
    var button = form.querySelector("button[type=submit]");
    var message = form.getAttribute("data-busy-text") || "Working, please wait";
    form.setAttribute("data-busy", "1");
    if (button) {
      button.dataset.label = button.textContent;
      button.textContent = message;
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
    }
    var live = form.querySelector("[data-busy-live]");
    if (live) { live.textContent = message; }
  });

  // Back button (page restored from the browser cache): make the button usable again.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) { return; }
    document.querySelectorAll("form[data-busy-form]").forEach(reset);
  });
})();
