/* Apply form: quick checks before upload and a "Uploading..." state.
   The server repeats every check; this only saves a round trip. */
(function () {
  "use strict";

  var form = document.getElementById("apply-form");
  if (!form) { return; }

  var input = document.getElementById("resume");
  var button = document.getElementById("apply-submit");
  var errorBox = document.getElementById("resume-error");
  var dropzone = document.getElementById("resume-dropzone");
  var fileName = document.getElementById("resume-file-name");
  var maxBytes = parseInt(form.dataset.maxBytes, 10);
  var maxMb = form.dataset.maxMb;
  var idleLabel = button.textContent;

  function showFileName() {
    if (fileName) {
      fileName.textContent = input.files.length ? input.files[0].name : "No file selected";
    }
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.classList.add("d-block");
    input.classList.add("is-invalid");
    input.setAttribute("aria-invalid", "true");
  }

  function clearError() {
    errorBox.textContent = "";
    errorBox.classList.remove("d-block");
    input.classList.remove("is-invalid");
    input.removeAttribute("aria-invalid");
  }

  // Returns an error message, or "" when the chosen file looks fine.
  function problem(file) {
    if (!file) { return "Choose a resume file to upload."; }
    var name = file.name.toLowerCase();
    if (name.slice(-4) === ".doc") {
      return "Old .doc files are not supported. Save as .docx or PDF.";
    }
    if (name.slice(-4) !== ".pdf" && name.slice(-5) !== ".docx") {
      return "Upload a PDF or DOCX file.";
    }
    if (file.size === 0) { return "This file is empty. Choose your resume and try again."; }
    if (file.size > maxBytes) { return "This file is larger than " + maxMb + " MB. Choose a smaller file."; }
    return "";
  }

  function resetButton() {
    button.disabled = false;
    button.textContent = idleLabel;
  }

  input.addEventListener("change", function () {
    var message = input.files.length ? problem(input.files[0]) : "";
    if (message) {
      showError(message);
      input.value = "";  // do not keep a file that would be rejected
    } else {
      clearError();
    }
    showFileName();
  });

  if (dropzone) {
    ["dragenter", "dragover"].forEach(function (eventName) {
      dropzone.addEventListener(eventName, function (event) {
        event.preventDefault();
        dropzone.classList.add("is-dragging");
      });
    });

    ["dragleave", "drop"].forEach(function (eventName) {
      dropzone.addEventListener(eventName, function (event) {
        event.preventDefault();
        dropzone.classList.remove("is-dragging");
      });
    });

    dropzone.addEventListener("drop", function (event) {
      input.files = event.dataTransfer.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  form.addEventListener("submit", function (event) {
    var message = problem(input.files[0]);
    if (message) {
      event.preventDefault();
      showError(message);
      return;
    }
    clearError();
    button.disabled = true;  // stops a second click while the file uploads
    button.textContent = "Uploading...";
  });

  // Coming back with the browser's Back button must not leave a dead button.
  window.addEventListener("pageshow", resetButton);
})();
