(function () {
  "use strict";

  function resolveSeason(date) {
    const month = date.getMonth();
    return month === 11 || month === 0 ? "holiday" : "neutral";
  }

  function applySeasonArtwork(season) {
    document.querySelectorAll("[data-pip-pose]").forEach((img) => {
      const pose = img.getAttribute("data-pip-pose");
      if (pose) {
        const currentSrc = img.getAttribute("src") || "";
        const prefix = currentSrc.startsWith("/") ? "/" : "";
        img.setAttribute("src", prefix + "assets/mascot/" + season + "/pip-" + pose + ".png");
      }
    });
  }

  function readContactEmail() {
    const raw = window.SURESIGHT_LANDING_CONFIG;
    if (!raw || typeof raw !== "object" || typeof raw.contactEmail !== "string") {
      return "";
    }
    return raw.contactEmail.trim();
  }

  function applyContactInfo(contactEmail) {
    if (!contactEmail) return;
    document.querySelectorAll("[data-contact-slot]").forEach((slot) => {
      slot.textContent = "";
      const link = document.createElement("a");
      link.href = "mailto:" + contactEmail;
      link.textContent = contactEmail;
      link.className = "inline-link";
      slot.appendChild(link);
    });
    const footerLinks = document.querySelector("[data-footer-links]");
    if (footerLinks && !footerLinks.querySelector("[data-contact-link]")) {
      const contactLink = document.createElement("a");
      contactLink.href = "mailto:" + contactEmail;
      contactLink.textContent = "Contact";
      contactLink.setAttribute("data-contact-link", "");
      footerLinks.appendChild(contactLink);
    }
  }

  applySeasonArtwork(resolveSeason(new Date()));
  applyContactInfo(readContactEmail());
})();
