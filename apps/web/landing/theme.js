(function () {
  "use strict";

  const THEME_STORAGE_KEY = "suresight-color-scheme";

  function resolveInitialTheme() {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      // Ignore storage restrictions.
    }
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const nextLabel = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
    document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
      button.setAttribute("aria-label", nextLabel);
      button.setAttribute("title", nextLabel);
    });
    document.querySelectorAll("picture source[media]").forEach((source) => {
      const srcset = source.getAttribute("srcset") || "";
      if (srcset.includes("-dark.png")) {
        source.setAttribute("media", theme === "dark" ? "all" : "not all");
      }
    });
  }

  let current = resolveInitialTheme();
  applyTheme(current);

  const toggleButtons = document.querySelectorAll("[data-theme-toggle]");
  const syncScrollState = () => {
    const isScrolled = window.scrollY > 24;
    toggleButtons.forEach((button) => {
      button.classList.toggle("is-scrolled", isScrolled);
    });
  };
  syncScrollState();
  window.addEventListener("scroll", syncScrollState, { passive: true });

  toggleButtons.forEach((button) => {
    button.addEventListener("click", () => {
      current = current === "dark" ? "light" : "dark";
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, current);
      } catch {
        // Theme still updates for this session when storage is blocked.
      }
      applyTheme(current);
    });
  });

  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    mq.addEventListener("change", (event) => {
      try {
        const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
        if (saved === "light" || saved === "dark") return;
      } catch {
        // Fall through to system preference.
      }
      current = event.matches ? "dark" : "light";
      applyTheme(current);
    });
  }
})();
