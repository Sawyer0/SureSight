import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const LANDING_DIR = path.dirname(fileURLToPath(import.meta.url));
const OUTPUT_PATH = path.join(LANDING_DIR, "config.js");

function requireApiBaseUrl(raw) {
  const value = (raw ?? "").trim().replace(/\/+$/, "");
  if (!value) {
    throw new Error("LANDING_API_BASE_URL is required (for example: https://api.suresight.app)");
  }
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error(`LANDING_API_BASE_URL is not a valid URL: ${value}`);
  }
  if (parsed.pathname !== "/" && parsed.pathname !== "") {
    throw new Error(`LANDING_API_BASE_URL must be a bare origin with no path: ${value}`);
  }
  if (parsed.search || parsed.hash) {
    throw new Error(`LANDING_API_BASE_URL must not include query or fragment parts: ${value}`);
  }
  const isLocal = ["localhost", "127.0.0.1", "[::1]"].includes(parsed.hostname);
  if (parsed.protocol !== "https:" && !(parsed.protocol === "http:" && isLocal)) {
    throw new Error(`LANDING_API_BASE_URL must use https outside localhost: ${value}`);
  }
  return parsed.origin;
}

function resolveTurnstileSiteKey(raw, allowEmpty) {
  const value = (raw ?? "").trim();
  if (!value && !allowEmpty) {
    throw new Error(
      "LANDING_TURNSTILE_SITE_KEY is required (set LANDING_ALLOW_EMPTY_TURNSTILE=1 only for local testing)"
    );
  }
  return value;
}

const apiBaseUrl = requireApiBaseUrl(process.env.LANDING_API_BASE_URL);
const turnstileSiteKey = resolveTurnstileSiteKey(
  process.env.LANDING_TURNSTILE_SITE_KEY,
  process.env.LANDING_ALLOW_EMPTY_TURNSTILE === "1"
);
const privacyUrl = (process.env.LANDING_PRIVACY_URL ?? "").trim();
const contactEmail = (process.env.LANDING_CONTACT_EMAIL ?? "").trim();

const config = {
  apiBaseUrl,
  turnstileSiteKey,
  privacyUrl,
  contactEmail,
};

const content = `window.SURESIGHT_LANDING_CONFIG = ${JSON.stringify(config, null, 2)};\n`;
fs.writeFileSync(OUTPUT_PATH, content, "utf8");
console.log(`Generated ${path.relative(process.cwd(), OUTPUT_PATH)}`);
