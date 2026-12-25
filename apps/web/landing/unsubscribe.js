(function () {
  "use strict";

  const REQUEST_TIMEOUT_MS = 15000;
  const COPY = {
    missingToken: "This link looks incomplete. Please open it again from your SureSight email.",
    rateLimited: "That's a lot of tries in a row. Please wait a few minutes and try again.",
    removed: "You're off the list. You're welcome back anytime.",
    failed: "We couldn't remove your email just now. Please try again in a moment.",
    busy: "Removing...",
    idle: "Remove my email",
  };

  function resolveSeason(date) {
    const month = date.getMonth();
    return month === 11 || month === 0 ? "holiday" : "neutral";
  }

  function applySeasonArtwork(season) {
    document.querySelectorAll("[data-pip-pose]").forEach((img) => {
      const pose = img.getAttribute("data-pip-pose");
      if (pose) {
        img.setAttribute("src", "assets/mascot/" + season + "/pip-" + pose + ".png");
      }
    });
  }

  function readApiBaseUrl() {
    const raw = window.SURESIGHT_LANDING_CONFIG;
    if (!raw || typeof raw !== "object" || typeof raw.apiBaseUrl !== "string") {
      return "";
    }
    return raw.apiBaseUrl.trim().replace(/\/+$/, "");
  }

  function setStatus(element, text, kind) {
    if (!element) return;
    element.textContent = text;
    element.classList.remove("is-error", "is-ok");
    if (kind === "error") element.classList.add("is-error");
    if (kind === "ok") element.classList.add("is-ok");
  }

  applySeasonArtwork(resolveSeason(new Date()));

  const button = document.querySelector("[data-unsubscribe-button]");
  const statusEl = document.querySelector("[data-unsubscribe-status]");
  const copyEl = document.querySelector("[data-unsubscribe-copy]");
  const params = new URLSearchParams(window.location.search);
  const token = (params.get("token") || "").trim();
  const apiBaseUrl = readApiBaseUrl();

  if (!token || token.length < 16) {
    setStatus(statusEl, COPY.missingToken, "error");
    if (button) button.hidden = true;
    return;
  }

  if (!button) return;

  button.addEventListener("click", async () => {
    if (button.disabled) return;
    if (!apiBaseUrl) {
      setStatus(statusEl, COPY.failed, "error");
      return;
    }
    button.disabled = true;
    button.textContent = COPY.busy;
    setStatus(statusEl, "", "");

    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

    try {
      const response = await fetch(apiBaseUrl + "/waitlist/unsubscribe", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ token: token }),
        signal: controller.signal,
      });
      if (response.status === 429) {
        setStatus(statusEl, COPY.rateLimited, "error");
        button.disabled = false;
        button.textContent = COPY.idle;
        return;
      }
      if (response.status === 400) {
        setStatus(statusEl, COPY.missingToken, "error");
        button.disabled = false;
        button.textContent = COPY.idle;
        return;
      }
      if (!response.ok) {
        setStatus(statusEl, COPY.failed, "error");
        button.disabled = false;
        button.textContent = COPY.idle;
        return;
      }
      if (copyEl) copyEl.textContent = COPY.removed;
      setStatus(statusEl, COPY.removed, "ok");
      button.hidden = true;
    } catch {
      setStatus(statusEl, COPY.failed, "error");
      button.disabled = false;
      button.textContent = COPY.idle;
    } finally {
      window.clearTimeout(timer);
    }
  });
})();
