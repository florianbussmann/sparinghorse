# Sparing Horse: Garmin Connect Personal API adapter (preview)

Based on upstream 0.103.0 (public mirror commit d8fd2c92413265ae609a9f2b47eebfdba97d6d9d).
Original license and authorship are retained (AGPL-3.0-or-later). This is a private-use
modified copy, not an official release or a Garmin product.

## Quick start on macOS/Linux

1. Unzip the archive into a new directory. Use a fresh database: do **not** copy a
   Runalyze or synthetic database into this directory. The sync protects against mixing sources.
2. In [Garmin Connect Web](https://connect.garmin.com/), go to Profile & Account →
   Settings → Personal API Key. Create a key, review and accept the terms, choose an
   expiry period (up to one year), and save it securely. Never share it in chat.
3. In a terminal inside the extracted folder:

   ```sh
   python3 -m venv venv
   venv/bin/pip install -r requirements.txt
   cp .env.example .env
   chmod 600 .env
   ```

4. Edit .env (e.g. with a text editor):

   ```dotenv
   SH_DATA_SOURCE=garmin
   SH_TZ=Europe/Berlin
   SH_SYNC_AT=22:00
   SH_SCHEDULE=1
   GARMIN_API_KEY=
   SH_GARMIN_TRIMP_MODEL=
   SH_GARMIN_REST_HR=
   SH_GARMIN_MAX_HR=
   ```

   Fill in the API key locally, or leave it blank and enter it in the application's
   Settings after starting. Select the applicable Banister TRIMP coefficient model
   (`male` or `female`). This is explicitly required because the two published
   coefficient sets differ. It is not inferred from your account.
   If Garmin's configured HR zones don't report resting and maximum heart rate,
   fill in those two values in bpm using your known Garmin settings. Do not guess.
   Restart after changing env variables; use Backfill all when changing HR parameters
   to recompute the load consistently.

5. Start with `bash run.sh`, open http://127.0.0.1:8770, and set a private passphrase.
   Configure the Garmin key in Settings if you didn't put it in .env.
   Click Sync now. The initial Garmin sync backfills up to the existing 60-page limit
   (100 activities/page), including available VO2max and a year of wellness history.
   For a large history, the first sync can take minutes. If syncing while the app's
   boot catch-up is in progress, it will queue behind that job.
6. Review actual recent activities, load, and the VO2max date before creating a goal.
   Sync now and Backfill all remain available. Once running, the app syncs nightly
   and refreshes existing plans after successful sync; page-load sync also remains.

To use Docker, build the original private service only:
```sh
mkdir -p data secrets backups
docker compose up -d --build sparinghorse
```
The original Compose configuration exposes a port; keep the service on a trusted
private network or restrict the port to localhost. Do not start the public showcase
with personal Garmin data. Garmin Personal API is for individual, non-commercial
use. Do not publish personal metrics. Never commit .env or the app's data/secrets.

## What changes

- Source selector: SH_DATA_SOURCE=garmin or runalyze (default if not set).
  Change source with a new database; the app refuses to mix activity IDs and load scales.
  Only Garmin mode uses GARMIN_API_KEY; Runalyze mode uses RUNALYZE_TOKEN as before.
- Garmin Personal API exchanges the key for a short-lived access token, caches it
  for 23 hours, refreshes on expiry or HTTP 401, and retries selected transient errors.
  Keys are never included in the exported source, logs, or new API payloads.
- Activity summary fields are converted to the app's existing km/sec/bpm contract.
  Multisport parent summaries are excluded to avoid counting the children twice.
  The original data-loading limit and history/upsert behavior remain.
- The adapter downloads original FIT files for profiles and parses recorded
  timestamps, distances, HR, cadence, elevation, GPS, and running dynamics where available.
  Optional cadence-playlist analysis can use the same FIT endpoint.
- Running VO2max comes from Garmin's official daily metrics endpoint. It substitutes
  for Runalyze effective VO2max; these are **not equivalent**. No VO2max value is invented.
  Recent VO2max is required; a measurement older than 42 days fails the new snapshot.
- Activity load is average-HR Banister TRIMP with a fixed HR envelope, not Garmin's
  proprietary load. The untouched original engine calculates 42/7-day fitness/fatigue
  and ACWR from this load. It is an approximation calibrated differently from the
  original author's athlete. Fitness comparison against the same local curve is not
  independent validation. No training load is fabricated if HR is missing or invalid.
- HRV, sleep, weight and resting HR synchronization are best-effort; exact fields
  vary by watch/API, and unsupported or missing metrics remain unavailable.
  The existing health staleness display recognizes Garmin-sourced rows.
- If recent runs have no valid TRIMP, the dashboard warns, the standard Generate
  endpoint refuses a fresh plan, and nightly progression is skipped. Existing plans
  should not be treated as up to date if sync is incomplete. Original health/readiness
  safety gates remain; neither app nor metrics establish medical clearance.
- No Garmin plan upload: the official Personal API is read-only. Original Suunto
  and COROS features are not removed. Intervals.icu is not implemented in this version.

## Verification and limitations

Offline: `python3 -m unittest discover -s test -p 'test_garmin_source.py' -v`
tests conversions, missing HR, token exchange/refresh, pagination, VO2max selection,
and bounded FIT archive handling. Python files were compiled; original sh_engine.py
is unchanged byte-for-byte.

The app's dependencies could not be installed in the editing environment (package
network access unavailable), so the Flask integration and upstream golden suite
were not executed here. The API was not called with a real Garmin key; payload
and FIT field behavior, wellness coverage, actual rate limits and data completeness
need verification on your account. This is a preview, not production-validated.
The original dashboard still contains some Runalyze-specific labels/diagnostics
that may not be meaningful in Garmin mode.

API reference:
- https://developer.garmin.com/gc-developer-program/personal/personal-api/
- https://developer.garmin.com/gc-developer-program/personal/swagger-docs/
- https://developer.garmin.com/gc-developer-program/personal/personal-faq/
