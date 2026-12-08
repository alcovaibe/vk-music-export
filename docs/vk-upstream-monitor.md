# VK Upstream Monitor

Independent GitHub Actions public-signal monitoring. No APK modifications, user analytics, VK credentials or media downloads.

## Sources and schedule

The workflow starts at minute 13 and 43 UTC each hour. Source intervals are in [config.json](../tools/vk-monitor/config.json). Public signals: VK API unauthenticated error envelope (recognized denial codes 5 and 15; changes between them remain observable), login and VK ID edge reachability, relevant public schema files, SDK tags and public documentation/rules text fingerprints. SDK tags do not establish the version of the mobile app distributed by VK. HTML fingerprints can be noisy; access restrictions, bot challenges and timeouts are not proof that VK changed its protocol.

First successful observation initializes a baseline. Two identical successive changed observations confirm a change; two consecutive failures (even with different error categories) open an availability incident. Pending observations are rechecked on the next scheduled run. An availability incident is closed automatically after a successful observation. Change issues remain open for developer review. Existing bot issues are reused; each confirmed occurrence gets its own persistent event ID, and retries suppress duplicates by that ID, including closed issues. The versioned state includes a pending delivery queue. Collection is persisted to the state branch before delivery, and failed deliveries remain queued. Invalid or unsupported state fails closed; restore a trusted commit rather than silently resetting baselines. No raw HTML, API bodies or credentials are retained. The state branch is created as an orphan, contains only state.json and stores public hashes, error categories, timestamps, schema file names and public app versions. Do not edit it manually.

## Enable and receive alerts

1. Merge the reviewed PR into main. In Actions > VK upstream monitor > Run workflow, choose main and run once to initialize state.
2. On the repository, select Watch > Custom > Issues (or All Activity). In GitHub notification settings enable email and/or GitHub Mobile. Notifications are governed by GitHub settings; a successful baseline run does not send an issue.
3. Review subsequent workflow runs and issues with the prefix [VK Monitor]. Availability alerts describe the runner's public observation, not confirmed service-wide failure.
4. Use the linked source and component to investigate. Close a change issue after manual review. Do not automatically modify the application in response.

GitHub Actions schedules are best effort and may be disabled after 60 days of inactivity in a public repo. Issues and contents write permission is required only on trusted main schedule/manual jobs. PR jobs run offline tests and a separate read-only diagnostic of all public sources for same-repository PRs. No external paid services or stored VK secrets are required. No artifacts are uploaded.

## Local verification

From repo root: `python3 -m unittest discover -s tools/vk-monitor -p 'test_*.py'`.
Optional public read-only dry run: `python3 tools/vk-monitor/monitor.py --state /tmp/vk-monitor-test.json --force --dry-run`. This does not write state or issues.

## Limitations and future extension

The public API error check is not a full login or music contract test; public schema does not describe every internal method. The existing PublicDeviceAuthProbeTest remains a separate opt-in check and is not enabled automatically. Authenticated read-only contract tests require a separately agreed authorized test setup; never store user access tokens or account data in this public state branch. No Telegram bot is configured.

## Official Android app releases

Six independent checks, every 60 minutes (pending changes rechecked on the next 30-minute run). Each observed change reports the previous and current version, including rollbacks; the first verified version is only a baseline. Each store has its own state and issue title.

| App | RuStore | AppGallery | Galaxy Store |
| --- | --- | --- | --- |
| VK (com.vkontakte.android) | [Listing](https://www.rustore.ru/catalog/app/com.vkontakte.android) | [C101104117](https://appgallery.huawei.com/app/C101104117) | [Listing](https://galaxystore.samsung.com/detail/com.vkontakte.android?cntyCd=RUS) |
| VK Music (com.uma.musicvk) | [Listing](https://www.rustore.ru/catalog/app/com.uma.musicvk) | [C101133225](https://appgallery.huawei.com/app/C101133225) | [Listing](https://galaxystore.samsung.com/detail/com.uma.musicvk?cntyCd=RUS) |

RuStore first reads the public storefront metadata endpoint backapi.rustore.ru/applicationData/overallInfo/<package>, sending the public storefront compatibility header ruStoreVerCode (247) and validating the success code and exact packageName before accepting versionName. Missing metadata identity is distinguished from a conflicting identity. If unavailable, it tries the catalog JSON-LD, then the visible release section after verifying the canonical or Open Graph listing URL (relative URLs supported), or the matching listing heading and exact version-history link when both URL metadata fields are absent. Both visible release heading formats are supported. Each failed parsing stage logs only a fixed diagnostic category. A package mismatch in metadata fails closed. The metadata endpoint is undocumented; only read-only metadata is requested. Huawei uses the anonymous public web storefront session and validates listing ID and package. Samsung uses the public web detail endpoint, requests RUS catalog and checks package identifiers when exposed. The latter two interfaces are undocumented and best effort; locale or country parameters do not guarantee region availability. No proxy, login, CAPTCHA bypass, APK download or seller token. A blocked, malformed, missing or ambiguous version is a source availability incident, not a release. Versions are not ordered numerically across stores. Same-version binary replacements are detected only when a comparable version code changes.

Reference for storefront interface formats: [AppGallery and RuStore web lookup](https://github.com/ziqq/flutter_in_store_app_version_checker) and [Galaxy Store web version field](https://gist.github.com/jzallas/c176c161c9fc3fc9702eb8ea71f0ac47). These are interface references, not runtime dependencies.

Read-only live diagnostic: `python3 tools/vk-monitor/monitor.py --state /tmp/vk-monitor-test.json --force --dry-run --stores-only`. The PR diagnostic checks 44 core sources plus four regional diagnostic shards with --require-all, so any failed source makes the job fail after all sources have been checked. The scheduled monitor still records independent availability incidents and preserves last good versions.

## Reliability

Public GET requests have at most one retry with bounded exponential backoff and jitter; Retry-After above 10 seconds defers retries to subsequent scheduled runs rather than ignoring the requested delay. The anonymous storefront session POST is not retried. The state branch is updated by fast-forward pushes only. If issue delivery fails, unrelated sources continue, the queue is persisted, and the workflow fails visibly. A crash after delivery but before acknowledgement is retried using the same event ID. A deleted or edited issue marker can still cause duplicates. The queue is bounded at 1000 events and fails closed on overflow. A state format migration preserves existing baseline records. Independent external heartbeat monitoring and state history retention are future work.

The documentation and rules probes use dev.vk.ru. Only those two probes may follow HTTPS redirects between the exact official hosts dev.vk.com and dev.vk.ru; unrelated hosts, credentials and nonstandard ports are rejected. API denial codes 5 and 15 are public signals, not evidence that authenticated music operations work.

## Stage 2 — public API and SDK monitoring

The [method registry](../tools/vk-monitor/api_methods.json) maps 26 method names, API versions, operation classes and affected Kotlin files. Read-only methods are probed without credentials or real user IDs; only public error code and error field names are persisted. Codes 3, 5, 7, 8, 15, 27, 28 and 100 are observable denials, not authorized success. Rate limits, challenges and unexpected responses are failures. No mutation method, execute call or QR/authentication stage is invoked by the scheduler. The existing opt-in anonymous pairing test remains separate. QR session creation, token issuance and authenticated response contracts cannot be verified without a separately authorized test design.

Public schema contracts for users, friends and auth track registered method presence, structural parameter fingerprints, response references and error declarations (excluding prose). Missing private audio/catalog or QR methods in the official schema are coverage limitations, not evidence that VK removed them. The original file-level schema signal is retained. Classifications include API_ADDED, API_REMOVED, API_CONTRACT_CHANGED, PUBLIC_API_SIGNAL_CHANGED and SDK source/release changes. Response references are tracked, not recursively dereferenced; the original schema tree can reveal related file changes.

VK ID Web SDK, VK ID Android SDK and VK Android SDK are monitored for tags, latest 20 releases and relevant master-branch source blob hashes including README/changelog. No SDK code is executed or downloaded as a dependency. This observes changes to selected files rather than every commit; tag/release windows can miss older history. SDK changes are indirect compatibility signals only. New API methods in tracked Kotlin sources require a registry update enforced by unit tests. No user tokens, credentials or message contents are stored.

## Stage 3 — storefront metadata and regional catalogs

Existing Android listings retain their verified version checks. Optional fields are extracted only from matching records when present: build code, APK size in bytes, Android SDK levels, release date, developer and changelog fingerprints. Missing or newly exposed optional fields on the same release do not generate false updates; a changed build code is observable without a version-name change. Free-form publisher and changelog strings are hashed, not printed. Metadata field availability depends on the public store response; no private seller API or APK download is used.

Eight additional catalog observations cover the two official package/track IDs in Google Play and Apple lookup, RU and US, every six hours. Apple lookup resultCount=0 and Google Play HTTP 404 are region-specific not-listed observations, not transport failures or proof of permanent removal. Google Play public pages may omit version/build information; only verified listing presence and exposed update date are tracked. Apple uses exact numeric track IDs and software records. Country parameters do not guarantee actual device eligibility. Historical official Apple IDs are monitored for reappearance; alternative/rebranded apps are not automatically trusted. The state branch and issue history preserve observed transitions; no claim of complete historical store release lists. Future retention/summary is stage 4.

## Former USSR regional coverage

All 14 countries outside Russia are represented in the [coverage matrix](../tools/vk-monitor/regions.json). Existing RU and US observations remain unchanged. Google Play and Apple use the country parameters gl and country. Samsung has individual official distribution codes for BY, EE, KZ, LV, LT and UA; the remaining eight are included in Samsung Global A and individual web request country codes are experimental. Huawei supports regional distribution, but the anonymous web endpoint's zone selector is undocumented: zone=ISO2 is tested as an experimental request only, with the original locale held constant. No geographic availability is asserted from a successful experimental result. Experimental observations and errors are stored separately per source, do not produce availability/change Issues, and do not gate CI; their diagnostic lines explicitly identify this scope. Confirmed-interface checks remain strict. No geo proxy, account, device impersonation or CAPTCHA bypass is used.

RuStore announced worldwide country selection on 2026-06-15. Its official developer console can restrict installation and updates by country, but the anonymous public catalog used here has no verified country selector. Preserve two existing listing observations rather than duplicating the same response for each country. The coverage matrix explicitly lists all 14 RuStore regions as unverified, pending an authoritative read-only selector.

Verified-interface regional source interval is 12 hours; experimental probes run every 24 hours. Production checks at most twelve extended sources per run, prioritizing pending confirmations, then oldest due. Manual production runs also have this budget. CI uses four read-only shards with at most two running concurrently. Regional country parameters are not proof of actual device availability or country-specific IP access. Experimental state records are observations only. Official references: https://support.apple.com/en-us/118205 ; https://support.google.com/googleplay/answer/2843119 ; https://developer.samsung.com/galaxy-store/galaxy-store-developer-api/content-publish-api/reference.html ; https://seller.samsungapps.com/notice/getNoticeDetail.as?csNoticeID=0000004723 ; https://consumer.huawei.com/en/support/content/en-us00685411/ ; https://www.rustore.ru/help/developers/publishing-and-verifying-apps/app-publication/choose-region ; https://vk.company.ru/ru/press/releases/12336/ .

Galaxy Store public error envelopes are checked for a matching country and compared against a deliberately nonexistent package in the same requested catalog, with a successful Samsung Internet listing as a positive control. Control results are cached per country for one process. Only equivalent error signatures (or narrowly recognized not-found messages with the same code) are classified as not-listed. Unknown errors, missing control listings and mismatched regions remain failures for strict sources. This is a catalog observation, not proof of installation eligibility. Experimental country requests do not trigger extra control queries.
