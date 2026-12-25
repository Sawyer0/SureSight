(function () {
  "use strict";

  const THEME_STORAGE_KEY = "suresight-color-scheme";
  const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
  const MAX_UTM_LENGTH = 120;
  const MAX_REFERRER_LENGTH = 300;
  const REQUEST_TIMEOUT_MS = 15000;
  const COPY = {
    busy: "Saving your spot...",
    idle: "Save my spot",
    surveyBusy: "Sending...",
    surveyIdle: "Send my answers",
    joined: "You're on the list! Your spot and your 7 free days are saved.",
    headerJoined: "See your spot",
    headerJoin: "Join the waitlist",
    networkError: "We couldn't save your spot just now. Please try again in a moment.",
    rateLimited: "That's a lot of tries in a row. Please wait a few minutes and try again.",
    turnstileError: "Please finish the quick check above and try again.",
    turnstileBlocked:
      "The quick check couldn't load. Please turn off any blocker for this page and refresh.",
    invalidEmail: "That email doesn't look quite right. Please check it and try again.",
    surveySaved: "Thanks! This helps us get SureSight to homes like yours sooner.",
    surveyError: "We couldn't send your answers, but your spot is still saved.",
  };

  const state = {
    joined: false,
    submitting: false,
    surveySubmitting: false,
    surveyToken: "",
    surveySubmitted: false,
    surveySkipped: false,
    ringCameraTypes: new Set(),
    usesAlexa: null,
    topPriority: null,
    turnstileLoadFailed: false,
    turnstileWidgets: new Map(),
    turnstileTokens: new Map(),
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

  function readConfig() {
    const raw = window.SURESIGHT_LANDING_CONFIG;
    if (!raw || typeof raw !== "object") {
      return { apiBaseUrl: "", turnstileSiteKey: "", privacyUrl: "", contactEmail: "" };
    }
    return {
      apiBaseUrl: typeof raw.apiBaseUrl === "string" ? raw.apiBaseUrl.trim().replace(/\/+$/, "") : "",
      turnstileSiteKey: typeof raw.turnstileSiteKey === "string" ? raw.turnstileSiteKey.trim() : "",
      privacyUrl: typeof raw.privacyUrl === "string" ? raw.privacyUrl.trim() : "",
      contactEmail: typeof raw.contactEmail === "string" ? raw.contactEmail.trim() : "",
    };
  }

  function populateFooterLinks(config) {
    const container = document.querySelector("[data-footer-links]");
    if (!container) return;
    if (config.contactEmail && !container.querySelector("[data-contact-link]")) {
      const contactLink = document.createElement("a");
      contactLink.href = "mailto:" + config.contactEmail;
      contactLink.textContent = "Contact";
      contactLink.setAttribute("data-contact-link", "");
      container.appendChild(contactLink);
    }
  }

  function captureAttribution(season) {
    const params = new URLSearchParams(window.location.search);
    const attribution = { mascot_season: season };
    ["utm_source", "utm_medium", "utm_campaign"].forEach((key) => {
      const value = params.get(key);
      if (value && value.trim()) {
        attribution[key] = value.trim().slice(0, MAX_UTM_LENGTH);
      }
    });
    if (document.referrer) {
      try {
        const parsed = new URL(document.referrer);
        if (parsed.protocol === "http:" || parsed.protocol === "https:") {
          attribution.referrer = (parsed.origin + parsed.pathname).slice(0, MAX_REFERRER_LENGTH);
        }
      } catch {
        return attribution;
      }
    }
    return attribution;
  }

  function setStatus(element, text, kind) {
    if (!element) return;
    element.textContent = text;
    element.classList.remove("is-error", "is-ok");
    if (kind === "error") element.classList.add("is-error");
    if (kind === "ok") element.classList.add("is-ok");
  }

  function syncSurfaces() {
    const headerCta = document.querySelector(".header-cta");
    if (headerCta) {
      headerCta.setAttribute("href", state.joined ? "#waitlist-surface-hero" : "#waitlist-form");
      headerCta.textContent = state.joined ? COPY.headerJoined : COPY.headerJoin;
    }

    document.querySelectorAll("[data-waitlist-surface]").forEach((surface) => {
      const form = surface.querySelector("[data-waitlist-form]");
      const panel = surface.querySelector("[data-survey-panel]");
      const submitButton = surface.querySelector("[data-submit-button]");
      const surveySubmit = surface.querySelector("[data-survey-submit]");
      const surveySkip = surface.querySelector("[data-survey-skip]");

      if (form) form.hidden = state.joined;
      if (panel) panel.hidden = !state.joined;
      if (submitButton) {
        submitButton.disabled = state.submitting;
        submitButton.textContent = state.submitting ? COPY.busy : COPY.idle;
      }
      if (surveySubmit) {
        surveySubmit.disabled =
          state.surveySubmitting || state.surveySubmitted || state.surveySkipped;
        surveySubmit.hidden = state.surveySubmitted || state.surveySkipped;
        surveySubmit.textContent = state.surveySubmitting ? COPY.surveyBusy : COPY.surveyIdle;
      }
      if (surveySkip) {
        surveySkip.disabled = state.surveySubmitting;
        surveySkip.hidden = state.surveySubmitted || state.surveySkipped;
      }

      surface.querySelectorAll("[data-chip-group]").forEach((group) => {
        const groupName = group.getAttribute("data-chip-group");
        group.querySelectorAll(".chip-button").forEach((button) => {
          const value = button.getAttribute("data-value");
          let selected = false;
          if (groupName === "ring_camera_types") {
            selected = state.ringCameraTypes.has(value);
          } else if (groupName === "uses_alexa") {
            selected = state.usesAlexa === value;
          } else if (groupName === "top_priority") {
            selected = state.topPriority === value;
          }
          button.setAttribute("aria-pressed", selected ? "true" : "false");
          button.disabled =
            state.surveySubmitting || state.surveySubmitted || state.surveySkipped;
        });
      });
    });
  }

  function resetTurnstileWidgets() {
    if (!window.turnstile || typeof window.turnstile.reset !== "function") return;
    state.turnstileWidgets.forEach((widgetId, surfaceKey) => {
      window.turnstile.reset(widgetId);
      state.turnstileTokens.set(surfaceKey, "");
    });
  }

  function mountTurnstile(config) {
    if (!config.turnstileSiteKey) return;
    const renderWidgets = () => {
      if (!window.turnstile || typeof window.turnstile.render !== "function") return;
      document.querySelectorAll("[data-waitlist-surface]").forEach((surface) => {
        const surfaceKey = surface.getAttribute("data-waitlist-surface");
        const slot = surface.querySelector("[data-turnstile-slot]");
        if (!surfaceKey || !slot || state.turnstileWidgets.has(surfaceKey)) return;
        const widgetId = window.turnstile.render(slot, {
          sitekey: config.turnstileSiteKey,
          callback: (token) => {
            state.turnstileTokens.set(surfaceKey, token || "");
          },
          "expired-callback": () => {
            state.turnstileTokens.set(surfaceKey, "");
          },
          "error-callback": () => {
            state.turnstileTokens.set(surfaceKey, "");
          },
        });
        state.turnstileWidgets.set(surfaceKey, widgetId);
      });
    };

    if (window.turnstile && typeof window.turnstile.render === "function") {
      renderWidgets();
      return;
    }

    const script = document.createElement("script");
    script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
    script.async = true;
    script.defer = true;
    script.onload = renderWidgets;
    script.onerror = () => {
      state.turnstileLoadFailed = true;
      document.querySelectorAll("[data-form-status]").forEach((el) => {
        setStatus(el, COPY.turnstileBlocked, "error");
      });
    };
    document.head.appendChild(script);
  }

  async function fetchWithTimeout(url, options) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
      return await fetch(url, Object.assign({}, options, { signal: controller.signal }));
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function submitWaitlistForm(form, surface, config, attribution) {
    if (state.submitting) return;
    const surfaceKey = surface.getAttribute("data-waitlist-surface") || "hero";
    const statusEl = surface.querySelector("[data-form-status]");
    const emailInput = form.querySelector('input[name="email"]');
    const honeypotInput = form.querySelector('input[name="honeypot"]');
    const email = emailInput ? emailInput.value.trim().toLowerCase() : "";

    if (!email || email.length > 254 || !EMAIL_PATTERN.test(email)) {
      setStatus(statusEl, COPY.invalidEmail, "error");
      if (emailInput) emailInput.focus();
      return;
    }
    if (!config.apiBaseUrl) {
      setStatus(statusEl, COPY.networkError, "error");
      return;
    }
    if (config.turnstileSiteKey && state.turnstileLoadFailed) {
      setStatus(statusEl, COPY.turnstileBlocked, "error");
      return;
    }
    const turnstileToken = state.turnstileTokens.get(surfaceKey) || "";
    if (config.turnstileSiteKey && !turnstileToken) {
      setStatus(statusEl, COPY.turnstileError, "error");
      return;
    }

    const body = Object.assign(
      {
        email: email,
        honeypot: honeypotInput ? honeypotInput.value : "",
        turnstile_token: turnstileToken || null,
      },
      attribution
    );

    state.submitting = true;
    setStatus(statusEl, "", "");
    syncSurfaces();

    try {
      const response = await fetchWithTimeout(config.apiBaseUrl + "/waitlist", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
      });

      if (response.status === 429) {
        setStatus(statusEl, COPY.rateLimited, "error");
        resetTurnstileWidgets();
        return;
      }
      if (response.status === 422) {
        setStatus(statusEl, COPY.invalidEmail, "error");
        if (emailInput) emailInput.focus();
        resetTurnstileWidgets();
        return;
      }
      if (response.status === 400) {
        const errorBody = await response.json().catch(() => null);
        const errorCode =
          errorBody && errorBody.detail && typeof errorBody.detail === "object"
            ? errorBody.detail.code
            : "";
        setStatus(
          statusEl,
          errorCode === "turnstile_failed" ? COPY.turnstileError : COPY.invalidEmail,
          "error"
        );
        resetTurnstileWidgets();
        return;
      }
      if (!response.ok) {
        setStatus(statusEl, COPY.networkError, "error");
        resetTurnstileWidgets();
        return;
      }
      const data = await response.json();
      if (!data || data.status !== "joined" || typeof data.survey_token !== "string") {
        setStatus(statusEl, COPY.networkError, "error");
        resetTurnstileWidgets();
        return;
      }

      state.joined = true;
      state.surveyToken = data.survey_token;
      syncSurfaces();

      const nextTitle = surface.querySelector(".survey-title");
      if (nextTitle) {
        nextTitle.setAttribute("tabindex", "-1");
        nextTitle.focus();
      }
    } catch {
      setStatus(statusEl, COPY.networkError, "error");
      resetTurnstileWidgets();
    } finally {
      state.submitting = false;
      syncSurfaces();
    }
  }

  async function submitSurvey(surface, config) {
    if (state.surveySubmitting || state.surveySubmitted || state.surveySkipped) return;
    const statusEl = surface.querySelector("[data-survey-status]");
    if (!config.apiBaseUrl || !state.surveyToken) {
      setStatus(statusEl, COPY.surveyError, "error");
      return;
    }

    state.surveySubmitting = true;
    syncSurfaces();

    try {
      const response = await fetchWithTimeout(config.apiBaseUrl + "/waitlist/survey", {
        method: "PATCH",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          survey_token: state.surveyToken,
          ring_camera_types: Array.from(state.ringCameraTypes),
          uses_alexa: state.usesAlexa,
          top_priority: state.topPriority,
        }),
      });
      if (!response.ok) {
        setStatus(statusEl, COPY.surveyError, "error");
        return;
      }
      state.surveySubmitted = true;
      document.querySelectorAll("[data-survey-status]").forEach((el) => {
        setStatus(el, COPY.surveySaved, "ok");
      });
    } catch {
      setStatus(statusEl, COPY.surveyError, "error");
    } finally {
      state.surveySubmitting = false;
      syncSurfaces();
    }
  }

  function bindEvents(config, attribution) {
    document.querySelectorAll("[data-waitlist-surface]").forEach((surface) => {
      const form = surface.querySelector("[data-waitlist-form]");
      if (form) {
        form.addEventListener("submit", (event) => {
          event.preventDefault();
          void submitWaitlistForm(form, surface, config, attribution);
        });
      }

      surface.querySelectorAll("[data-chip-group]").forEach((group) => {
        const groupName = group.getAttribute("data-chip-group");
        group.querySelectorAll(".chip-button").forEach((button) => {
          button.addEventListener("click", () => {
            if (state.surveySubmitted || state.surveySkipped) return;
            const value = button.getAttribute("data-value");
            if (!value) return;
            if (groupName === "ring_camera_types") {
              if (state.ringCameraTypes.has(value)) {
                state.ringCameraTypes.delete(value);
              } else {
                state.ringCameraTypes.add(value);
              }
            } else if (groupName === "uses_alexa") {
              state.usesAlexa = state.usesAlexa === value ? null : value;
            } else if (groupName === "top_priority") {
              state.topPriority = state.topPriority === value ? null : value;
            }
            syncSurfaces();
          });
        });
      });

      const surveySubmit = surface.querySelector("[data-survey-submit]");
      if (surveySubmit) {
        surveySubmit.addEventListener("click", () => {
          void submitSurvey(surface, config);
        });
      }

      const surveySkip = surface.querySelector("[data-survey-skip]");
      if (surveySkip) {
        surveySkip.addEventListener("click", () => {
          state.surveySkipped = true;
          document.querySelectorAll("[data-survey-status]").forEach((el) => {
            setStatus(el, COPY.joined, "ok");
          });
          syncSurfaces();
        });
      }
    });
  }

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

  function initThemeToggle() {
    let current = resolveInitialTheme();
    applyTheme(current);

    document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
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
  }

  initThemeToggle();
  const season = resolveSeason(new Date());
  applySeasonArtwork(season);
  const config = readConfig();
  populateFooterLinks(config);
  const attribution = captureAttribution(season);
  bindEvents(config, attribution);
  mountTurnstile(config);
  syncSurfaces();
})();
