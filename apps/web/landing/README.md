# SureSight Landing & Waitlist

Self-contained static site served on SureSight's public landing domain, completely separate from `apps/web/src/`.

## Files

- `index.html` - Main landing page and synchronized 2-step waitlist form.
- `support.html` - Ring Appstore Support page.
- `privacy.html` - Plain-English Privacy Policy page.
- `terms.html` - Terms of Service page.
- `unsubscribe.html` - Explicit confirmation page that removes a subscriber via `POST /waitlist/unsubscribe`.
- `404.html` - Missing-page view with `pip-lost`.
- `styles.css` - SureSight light/dark tokens, radii, touch targets, and reduced-motion-safe Pip animations.
- `landing.js` - Season resolver, UTM/referrer capture, Turnstile lazy-loading, and progressive waitlist form.
- `unsubscribe.js` - Explicit `POST /waitlist/unsubscribe` submission logic.
- `pages.js` - Shared season artwork and optional `contactEmail` wiring for Support, Privacy, and Terms pages.
- `config.example.js` - Template for runtime `config.js`.
- `package.json` - Local `npm run dev` script so running inside `apps/web/landing/` serves this static site instead of walking up to the Next.js app.
- `assets/` - Self-contained mascot and neutral icon copies synced from `apps/web/public/`.

## Setup & Local Preview

1. Create `config.js` from `config.example.js` (gitignored, do not commit environment-specific keys):

   ```sh
   cp apps/web/landing/config.example.js apps/web/landing/config.js
   ```

2. Sync mascot and icon assets whenever seasonal Pip artwork changes:

   ```sh
   uv run python scripts/sync_landing_assets.py
   ```

3. Serve the folder locally at `http://127.0.0.1:4173`:

   ```sh
   cd apps/web/landing && npm run dev
   ```

## Deployment Notes

Deploy `apps/web/landing/` to the existing frontend host mapped to the landing domain, generating `config.js` with `apiBaseUrl` (the API origin), `turnstileSiteKey` (the Cloudflare Turnstile site key), and optional `privacyUrl` / `contactEmail`. Configure the API with:

- `SURESIGHT_API_WAITLIST_ORIGIN`
- `SURESIGHT_API_WAITLIST_TRUSTED_PROXIES`
- `SURESIGHT_API_WAITLIST_EMAIL_DAILY_CAP` (default `250`)
- `SURESIGHT_API_TURNSTILE_SECRET_KEY` (required in `production`)
