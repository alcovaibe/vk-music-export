# VK Upstream Monitor

Independent GitHub Actions public-signal monitoring. No APK modifications, user analytics, VK credentials or media downloads.

## Sources and schedule

The workflow starts at minute 13 and 43 UTC each hour. Source intervals are in [config.json](../tools/vk-monitor/config.json). Public signals: VK API unauthenticated error envelope (recognized denial codes 5 and 15; changes between them remain observable), login and VK ID edge reachability, relevant public schema files, SDK tags and public documentation/rules text fingerprints. SDK tags do not establish the version of the mobile app distributed by VK. HTML fingerprints can be noisy; access restrictions, bot challenges and timeouts are not proof that VK changed its protocol.

First successful observation initializes a baseline. Two identical successive changed observations confirm a change; two consecutive failures (even with different error categories) open an availability incident. Pending observations are rechecked on the next scheduled run. An availability incident normally closes after a successful observation. Legal recovery requires matching verified documents in two consecutive collections. Confirmed events have stable IDs. Production saves the pending queue before sending Telegram notifications. A crash after delivery but before the final save can cause a repeat notification.

## Private state and alerts

Only the production jobs on main can request short-lived GitHub OIDC identities. The storage gateway checks the signed identity and workflow before allowing access to a fixed set of objects. Public checks do not need bot tokens or S3 credentials. Pull requests use independent dry runs and publish their public observations in Actions logs.

The initial load imports the current vk-monitor-state branch only when the private archive and migration marker are both absent. Invalid state, failed authorization and conditional write conflicts stop the job. Inspect two successful saves and a subsequent load before removing the old branch. Old public workflow runs, branches and Issues may remain in history.

The archive contains README.md, state.json, status.json and backups/index.json. Diagnostics creates a separate private report. Delivery timestamps in the archive refer to acceptance into the private outbox. The notification service retries downstream delivery independently. A crash between delivery and acknowledgement can produce a duplicate.

## Local verification

From repo root: `python3 -m unittest discover -s tools/vk-monitor -p 'test_*.py'`.
Optional public read-only dry run: `python3 tools/vk-monitor/monitor.py --state /tmp/vk-monitor-test.json --force --dry-run`. This does not write state or issues.

## Limitations and future extension

The public API error check is not a full login or music contract test; public schema does not describe every internal method. The existing PublicDeviceAuthProbeTest remains a separate opt-in check and is not enabled automatically. Authenticated read-only contract tests require a separately agreed authorized test setup; never store user access tokens or account data in this public state branch. Production uses the private notification outbox described above. No bot token is passed to the probes.

## Official Android app releases

Eight independent version checks are due every 60 minutes; pending changes are due for confirmation after 30 minutes. Actual execution depends on the automatic scheduler and batch capacity. Each observed change reports the previous and current version, including rollbacks; the first verified version is only a baseline. Each store has its own observation and event history.

| App | RuStore | AppGallery | Galaxy Store | Xiaomi GetApps |
| --- | --- | --- | --- | --- |
| VK (com.vkontakte.android) | [Listing](https://www.rustore.ru/catalog/app/com.vkontakte.android) | [C101104117](https://appgallery.huawei.com/app/C101104117) | [Listing](https://galaxystore.samsung.com/detail/com.vkontakte.android?cntyCd=RUS) | [43251](https://global.app.mi.com/details?id=com.vkontakte.android) |
| VK Music (com.uma.musicvk) | [Listing](https://www.rustore.ru/catalog/app/com.uma.musicvk) | [C101133225](https://appgallery.huawei.com/app/C101133225) | [Listing](https://galaxystore.samsung.com/detail/com.uma.musicvk?cntyCd=RUS) | [1644302](https://global.app.mi.com/details?id=com.uma.musicvk) |

RuStore first reads the public storefront metadata endpoint backapi.rustore.ru/applicationData/overallInfo/<package>, sending the public storefront compatibility header ruStoreVerCode (247) and validating the success code and exact packageName before accepting versionName. Missing metadata identity is distinguished from a conflicting identity. If unavailable, it tries the catalog JSON-LD, then the visible release section after verifying the canonical or Open Graph listing URL (relative URLs supported), or the matching listing heading and exact version-history link when both URL metadata fields are absent. Both visible release heading formats are supported. Each failed parsing stage logs only a fixed diagnostic category. A package mismatch in metadata fails closed. The metadata endpoint is undocumented; only read-only metadata is requested. Huawei uses the anonymous public web storefront session and validates listing ID and package. Samsung uses the public web detail endpoint, requests RUS catalog and checks package identifiers when exposed. The latter two interfaces are undocumented and best effort; locale or country parameters do not guarantee region availability. No proxy, login, CAPTCHA bypass, APK download or seller token. A blocked, malformed, missing or ambiguous version is a source availability incident, not a release. Versions are not ordered numerically across stores. Same-version binary replacements are detected only when a comparable version code changes.

Reference for storefront interface formats: [AppGallery and RuStore web lookup](https://github.com/ziqq/flutter_in_store_app_version_checker) and [Galaxy Store web version field](https://gist.github.com/jzallas/c176c161c9fc3fc9702eb8ea71f0ac47). These are interface references, not runtime dependencies.

Read-only live diagnostic: `python3 tools/vk-monitor/monitor.py --state /tmp/vk-monitor-test.json --force --dry-run --stores-only`. The PR diagnostic checks 45 non-legal core sources, four regional shards, sixteen world shards and a separate legal probe. CI reports verified coverage separately from execution correctness; external failures remain visibly unverified, while internal errors fail the job. A strict audit with `--require-all` still fails on any unverified source. The scheduled monitor records independent availability incidents and preserves last good versions.

### Xiaomi GetApps

Two additional independent sources bring the registry to 631 entries. The adapter reads the anonymous JSON endpoint used by the official public website: `https://global.app.mi.com/intl/web/api/app?packageName=<package>`. It accepts only the primary `app` object with the exact package name and pinned GetApps app ID from the table above. Recommendations, page text, ratings and download counters are not version evidence. No APK, device identifier, account, cookie, geographic proxy or extra dependency is used. This is a public listing observation, not verified country-specific installation availability; no regional GetApps replicas are registered.

Version names and exposed build codes, sizes, UTC release dates, developer fingerprints and changelog fingerprints use the existing sanitized snapshot format. Unix milliseconds are converted to a UTC date; invalid optional fields are omitted. Raw publisher names, changelogs, descriptions and download URLs are not retained. The first valid observation establishes a silent baseline. A version/build change requires two matching observations; transient responses do not publish an update. Empty envelopes, mismatched identities, HTTP errors and missing versions are probe failures, never evidence of removal. Two failures use the existing availability incident lifecycle, preserving the last good version; a valid response recovers the incident. Versions are compared only within the same source, so a GetApps version behind RuStore is not itself a rollback.

HONOR App Market remains outside this PR: a verified public VK/VK Music listing and stable read-only version source have not yet been established. A phone deep link or the HONOR store landing page is not counted as coverage.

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

Verified-interface regional source interval is 12 hours; experimental probes run every 24 hours. Automatic production checks at most 24 extended regional sources per run. Confirmation, refresh and initial-observation queues share capacity. Manual scans use a separate total budget of 36 sources. CI uses four read-only shards with at most two running concurrently. Regional country parameters are not proof of actual device availability or country-specific IP access. Experimental state records are observations only. Official references: https://support.apple.com/en-us/118205 ; https://support.google.com/googleplay/answer/2843119 ; https://developer.samsung.com/galaxy-store/galaxy-store-developer-api/content-publish-api/reference.html ; https://seller.samsungapps.com/notice/getNoticeDetail.as?csNoticeID=0000004723 ; https://consumer.huawei.com/en/support/content/en-us00685411/ ; https://www.rustore.ru/help/developers/publishing-and-verifying-apps/app-publication/choose-region ; https://vk.company.ru/ru/press/releases/12336/ .

Galaxy Store public error envelopes are checked for a matching country and compared against a deliberately nonexistent package in the same requested catalog, with a successful Samsung Internet listing as a positive control. Control results are cached per country for one process. Only equivalent error signatures (or narrowly recognized not-found messages with the same code) are classified as not-listed. Unknown errors, missing control listings and mismatched regions remain failures for strict sources. This is a catalog observation, not proof of installation eligibility. Experimental country requests do not trigger extra control queries.

### Samsung: неопределённый ответ не является обновлением приложения

В живых региональных CI-проверках встречались коды `9901` для VK и `9904` для VK Музыки, включая страны Балтии. Для этих ответов не используем неподтверждённую трактовку как удаления, отсутствия или обновления приложения. Код может продолжить приходить после исправления коллектора: в таком случае источник остаётся явно неподтверждённым.

Корректный конверт с совпадающей страной и таким кодом отражается как `unresolved`, с машинной причиной `store-catalog-unresolved-9901` / `store-catalog-unresolved-9904`. Региональные проверки возвращают ограниченное диагностическое наблюдение; основной источник версии использует такую же классификацию через фиксированную ошибку определения версии. Ни один из путей не обновляет `last_success`, не заменяет подтверждённый эталон, не продвигает диагностический ответ из кандидата в эталон и не создаёт событие `change` или новый инцидент доступности. Неопределённое наблюдение сбрасывает незавершённое подтверждение изменения. Существующий инцидент сохраняется до подтверждённого ответа; при нём плановый интервал уменьшается до минимума из базового интервала и шести часов. Без инцидента действует обычный интервал источника. Повторные неопределённые ответы не занимают очередь 30-минутных подтверждений.

Строгий аудит считает такой источник неподтверждённым. CI-проба явно выводит `unresolved`, сохраняя различие между исполнением проверки и охватом. Dashboard отдельно показывает код каталога и последнюю подтверждённую версию: прежняя версия в строке с `unresolved` является историческим наблюдением. Сырые сообщения Samsung не выводятся в логи и Issues.

Старое состояние, в котором `unresolved` уже попал в `baseline` или `candidate`, остаётся читаемым. Его прежнее `last_success` не показывается как достоверное время. При следующем неопределённом ответе это недостоверное время удаляется из записи; реальные эталоны, номера событий и существующие инциденты сохраняются. После первого подтверждённого результата диагностический старый эталон переинициализируется без события обновления/возврата приложения. Изменение реального эталона по-прежнему требует двух совпадающих последовательных наблюдений.

Проверка страны применяется и к успешному `DetailMain`, и к конверту ошибки, и к положительному контролю. Противоречащие друг другу поля страны отклоняются. Для основного российского источника принимаются стандартные обозначения `RUS` / `RU`. Отсутствие поля страны не доказывает фактическую региональную доступность. Другие коды по-прежнему требуют контрольных запросов или дают ошибку; транспортные сбои, подмена package и неправильные конверты сохраняют прежнюю строгую обработку. Коды `9901/9904` не вызывают запросы других контрольных пакетов. Повтор с другим языком описан ниже.

Две проверки 12 декабря 2026 года охватили 15 каталогов. В RU, BY, KZ и UA
магазин вернул карточки обоих приложений. В AM, AZ, EE, GE, KG, LV, LT, MD,
TJ, TM и UZ магазин ответил кодом 9901 для VK и 9904 для VK Музыки.
Во всех каталогах карточка Samsung Internet открылась, а отсутствующий
контрольный пакет получил 9900. Это наблюдения конкретных запросов.

Если совпали страна, код, ожидаемая формулировка ответа и пакет, отчёт
уточняет причину в `catalog_reason`. Для 9904 значение
`country-or-mcc-unsupported` означает, что каталог сообщил об ограничении
страны или мобильного кода страны. Для 9901 значение `ambiguous-status`
означает, что публикация приостановлена, прекращена или её статус неизвестен.
Старые записи и ответы с другой формулировкой остаются без уточнения.
Оба результата сохраняют статус `unresolved`. Контрольные запросы выполнены
отдельно и не увеличивают штатную нагрузку. В журнале и состоянии остаются
только фиксированные категории диагностики, без текста ответа магазина.

Схема `state.json` и версия формата не меняются: фиксированная причина хранится в существующем поле `failure`. Очередь ранее записанных событий, история и резервные копии не удаляются. Issues #144–146 отражают старую ошибку классификации; исправление этой ошибки не является подтверждением доступности VK в соответствующих каталогах.

The official Samsung app links supplied by the maintainer are retained separately in source configuration: https://apps.samsung.com/appquery/appDetail.as?appId=com.vkontakte.android and https://apps.samsung.com/appquery/appDetail.as?appId=com.uma.musicvk . These links are not verified regional metadata interfaces; the existing public JSON lookup remains the probe. VK documentation HTML validation now distinguishes explicit challenge titles/forms from mentions of CAPTCHA in substantial API reference text with at least three official documentation links. A failed content validation retries once after three seconds on the same URL. Persistent invalid pages remain strict failures; no schema fingerprint is substituted for actual HTML content. Sanitized diagnostic categories and lengths are logged.

## Worldwide Google Play coverage

All 249 ISO 3166-1 alpha-2 countries and territories are requested for both packages (498 observations). Existing 16 regions keep their cadence; 233 additional regions run every 48 hours with an independent budget of 48 per automatic run. Sixteen read-only CI shards validate the additional requests. ISO codes include territories without confirmed independent Google Play storefronts: a gl parameter is only a requested catalog, not proof of regional support or actual install eligibility. HTTP 404 is a public listing observation, not proof of removal. No account or device is used. Google paid app availability reference: https://support.google.com/googleplay/answer/143779 .


## Stage 4 — operational infrastructure

The private R2 object live.zip contains state.json, status.json and README.md atomically with the durable notification queue. The dashboard contains source status, timestamps, next due, incidents, versions, state size, recent runs and UTC 1/7/30-day aggregate counters. Counters measure public HTTP attempts/retries (not GitHub notification API calls), collection duration and events; detection latency cannot be inferred without an upstream event timestamp. History retains up to 2,000 confirmed events (400-character detail excerpt), 96 recent runs and 366 daily aggregates. Old public Issues remain historical records.

A separate hourly watchdog runs only on main in production, reads state without writing it, sends Telegram alerts on status changes and reports recovery. It flags missing initial state, invalid state, stale heartbeat (90 min warning, 3 h critical), stale delivery, near-full queue, and overdue/unobserved sources. It shares GitHub infrastructure and cannot detect a total GitHub outage externally. A heartbeat means collection completed and state was published, not every source succeeded.

Adaptive scheduling keeps existing source intervals, prioritizes candidate confirmation (30 min), retries established failures within 6 h, slows worldwide not-listed sources to 72 h only after seven days of stable observations, and reserves ordinary-work budget against starvation. Long Retry-After on HTTP 429/503 is persisted per source and respected even on forced manual runs; no global host cooldown is inferred. Queue admission stops near capacity so pending events can be delivered before collection resumes.

Google Play listing returns/removals are grouped into Telegram messages by package and transition type, max 40 entries per batch. A failed delivery blocks later events for the same source; at most 16 notification batches per run. Other signals keep per-source incidents.

On the final save each UTC day, create a gzip state snapshot with SHA-256 and exact uncompressed length, verify it, and retain latest 30 daily, 12 weekly and 12 monthly selections (overlap deduplicated). The private archive contains actual compressed snapshots plus backups/index.json. All rolling backups share the same archive. Keep independent snapshots for disaster recovery. The backup action ensures today's snapshot exists; it does not overwrite an existing same-day snapshot.

Manual workflow modes: all, api, sdk, stores, google-play, region (ISO2 target), source (ID), diagnostics, backup, restore. Manual scans are bounded batches (up to 36 sources), not a full-registry request burst; use repeated dispatches for a wider scan. Diagnostics leaves live.zip unchanged. Restore requires exact UTC date and SHA-256 from index, both current and backup queues empty, validates schema and digest, keeps current operational history and monotonic sequences, then publishes through the serialized normal state workflow. Restore may re-observe changes after the old baseline. A corrupt current state requires offline recovery from a verified backup (no automatic destructive overwrite).

All production writes remain main-only; PR tests never publish state or Issues.

Watchdog also distinguishes scheduled collection from manual heartbeat and checks the newest backup digest. Store-wide cooldowns are propagated to all configured peers of the same store (or same host for non-store sources). PR tests exercise local Git tree publishing, restore integrity, grouped delivery retries, scheduling fairness and watchdog incident/recovery without writing remote state.


## Охват источников и ограниченные порции

Автоматические запуски GitHub Cron и Cloudflare используют одинаковые пределы: до 24 региональных и 48 мировых источников плюс основные источники, которым пора выполнить проверку. Источники обрабатываются последовательно: основной, региональный, мировой, затем следующий круг. В каждой очереди поочерёдно выбираются подтверждения/первая ошибка, повторные проверки и первые наблюдения. Непроверенные записи не вытесняют все повторные проверки, а подтверждения не занимают всю порцию. Внутри каждой группы сохраняется порядок от самых старых проверок. При бюджете меньше числа непустых групп выбираются самые старые записи; стандартные автоматические бюджеты позволяют обслужить каждую группу.

Параметр `--max-seconds 900` останавливает выбор следующего источника после 15 минут порции и сохраняет уже выполненную работу. Это мягкий предел, проверяемый между источниками: текущий сетевой запрос или браузерная проверка завершается по своим ограничениям. Следующая порция использует сохранённые времена и продолжает обслуживание очередей. Это оставляет время на публикацию состояния и уведомления внутри 28-минутного job. Проверки CI и строгий аудит не используют частичное выполнение; сочетание временного предела с dry-run/force запрещено. Ограничения `Retry-After` и общие паузы магазина сохраняются, принудительный запуск их не обходит. Параллельных HTTP-запросов не добавлено.

В `status.json` и dashboard добавлены два независимых показателя:

- `coverage.attempted` — число источников с выполненной попыткой, включая ошибки, неопределённые и экспериментальные ответы.
- `coverage.verified` — источники со статусом `observed` и отметкой успешного наблюдения. Ошибки, `unresolved`, экспериментальные результаты и ожидающие подтверждения кандидаты сюда не входят.

Процент попыток `coverage.attempted_percent` не означает процент доступных источников. Таблица `queues` отдельно показывает основные, региональные и мировые источники: всего, была попытка, подтверждены, ещё не проверены, пора проверить, просрочены и отложены сервером. Для ещё не проверенного источника с `Retry-After` публикуется фактическое `next_due`; пауза не считается успешной проверкой. Счётчики пересекаются: например, источник с прежним наблюдением может одновременно быть просрочен.

Симуляция проверяет первый обход всего настроенного реестра за 72 часа при запусках раз в 75 минут и ограничении 45 наблюдений на порцию (условные 20 секунд на источник). Это тест очереди с успешными синтетическими ответами, а не обещание срока реальной проверки: внешние ограничения, ошибки доставки, остановка GitHub и длительные проверки могут уменьшить охват. Конкретные источники и неподтверждённые ответы остаются видны в отчёте. Схема `state.json`, прежние эталоны, очередь событий, история и резервные копии сохраняются.

## Stage 5 — legal document monitoring

Seven official legal document addresses are configured (six new sources, existing vk-rules upgraded from generic HTML). Total: 628 sources. Public address evidence: VK Google Play listing links to vk.com/terms and vk.com/privacy; VK ecosystem agreement links to id.vk.com/terms and id.vk.com/privacy; VK Music published listing links to vk.com/legal/music_license and vk.com/legal/vkmusic_privacy; developer platform rules remain dev.vk.ru/ru/rules. Actual document extraction must be verified by live probes; an inaccessible or JavaScript-only page is not a valid baseline.

Each legal document is scheduled every six hours, with 30-minute confirmation of a candidate. The first baseline and every changed document require two matching observations. Legacy API rules whole-page hashes are migrated through a fresh baseline rather than generating a false change. The parser removes script, style, navigation, footer and known short interface labels, prefers main/article content, validates document identity and minimum content, normalizes whitespace and Unicode NFC, and fingerprints ordered blocks. It retains only SHA-256, recognized clause numbers and fixed topic labels, not full copyrighted legal text or raw HTML.

Changes are classified as LEGAL_RELEVANT_TEXT_CHANGED (keyword topic signals), LEGAL_OTHER_TEXT_CHANGED or LEGAL_DOCUMENT_ORDER_CHANGED. Both removed and added blocks are examined. Topics cover API access, auth, downloading/offline, automation, content rights, privacy, storage/transfer, restrictions, subscriptions and liability. Issue detail includes old/new fingerprints, block counts, affected clause numbers when present, and topic labels. This is heuristic review triage, not a legal opinion, proof of new restrictions, a full semantic diff or a kill switch. Manually compare the official document. Changes with no keyword hits are still reported.

Manual mode legal and dedicated read-only legal-live-probe CI job. Unverified content produces an explicit failure, not a new baseline. Transport failure retains the last valid baseline; existing two-failure incident and recovery logic applies. Redirects stay on configured exact VK hosts. No login, third-party mirror substitution, bypassing access controls or automatic application shutdown. Existing production state/notifications remain main-only.

### Legal transport diagnostics and public browser fallback

The six newly configured documents returned unverifiable HTML in the first live run (the API rules were verified). The adapter logs only rejection category and counts, never titles or raw content. When a document returns short or structurally unverified HTML twice, the ordinary public page can be rendered with the Chrome/ChromeDriver already provided by the Ubuntu runner. The same document path and approved exact VK hosts are required, and the rendered DOM must pass the same parser. An explicit login/challenge page or HTTP access denial does not trigger a browser retry. No account, CAPTCHA handling, access-control bypass, third-party text mirror, added Python package or disabled browser sandbox. Browser failures are explicit monitor failures and keep the last valid baseline. This fallback is not yet a guarantee of document coverage.

### Follow-up on the initial live browser results

The second live run verified four documents: API rules (106 blocks), VK privacy (126), VK ID terms (142), VK ID privacy (155). VK terms remained unverifiable; both music documents returned an undifferentiated ChromeDriver error. Only these three sources use the asynchronous browser mode: poll for two matching validated DOM snapshots within a bounded wait, independent of the page's full load event. WebDriver logs fixed error categories and phases; parser diagnostics contain only fixed reason labels and lengths. A single configured same-document public host alias may be tried on an unverified document, network failure or timeout (m.vk.com/terms, vk.ru/legal/music_license, vk.ru/legal/vkmusic_privacy). These alternatives are candidates, not independently verified coverage; a different document path, authentication/challenge or explicit access-denied result is never accepted or bypassed. The strict live legal check remains required. Browser mode does not change the four already verified source configurations.

The next live run verified five of seven documents; only the music license and music privacy policy failed document-route validation. The adapter now recognizes an exact music document identifier in either /legal/<identifier> or /legal?act=<identifier>, with an optional Russian-language selector. Different identifiers, generic legal pages, unrelated terms, authentication routes and unknown parameters remain rejected. This is a conservative candidate route equivalence, not confirmation of the actual redirect target. Rejected redirects now log only recognized public host/path structure and known selector values; arbitrary query values and account paths are omitted. No strict CI check was removed.


### Additional evidence and GitHub REST API failures

The latest run retained five verified legal documents, but the two original music URLs still redirected to unrecognized paths. The current RuStore listing for com.uma.musicvk (https://www.rustore.ru/catalog/app/com.uma.musicvk) explicitly publishes https://vk.com/terms/music as terms of use and https://vk.com/legal/vkmusic_privacy as privacy policy. The former is now an eighth independently monitored legal source (629 total); it does not replace the original subscription/license document. No assumption of document equivalence or successful extraction is made. Original strict validation and failure reporting remain intact.

Nine GitHub REST requests returned 403 in the same run. Status alone does not establish a rate limit. Confirmed rate-limit headers now produce a distinct github-rate-limited failure and cooldown, including X-RateLimit-Reset. Other 403 responses remain failures. Only the same-repository PR's read-only core probe receives the workflow token; it is attached solely to the exact HTTPS api.github.com/repos/VKCOM/ path as a non-redirected Authorization header. Scheduled collection remains anonymous and does not receive production write credentials. No personal access token or new secret is required.


## CI execution versus external coverage (current policy)

The latest strict PR run verified 5/8 legal sources. All three music-specific URLs still redirected away from verified document routes, despite ordinary public browser rendering; these remain genuine coverage gaps, not successful observations. The same run's core GitHub and all regional/world checks passed.

PR live jobs now use --ci-probe instead of --require-all: all configured sources are still attempted, and the step summary enumerates verified, unverified, deferred, experimental, unresolved and internal-error results. Only explicitly categorized external response failures are treated as coverage problems; unexpected failures, invalid snapshots, unknown reason categories, missing outcomes and browser/driver infrastructure errors fail the check. No continue-on-error is used for these jobs. Even 0/N verified is explicitly reported as zero coverage, not N successes.

Strict --require-all remains available; dispatch mode legal-audit runs the eight legal sources read-only with strict coverage failure and no production writes. This is separate from the PR execution acceptance criterion. Do not equate green PR CI with 8/8 legal document coverage. The historical strict-CI descriptions above describe the previous policy.

Current behavior: all sources remain scheduled, failures retain last valid baselines, repeated failures trigger Telegram alerts, successful recovery closes incidents. Dashboard now reports legal coverage separately from infrastructure heartbeat. The watchdog also flags recorded internal probe exceptions. No new URL guessing, login automation or challenge bypass. Actual full legal coverage remains an unresolved acceptance requirement; a trusted current public source or a separately authorized lawful retrieval environment is needed for the three unverified documents.

### Подтверждение восстановления юридических документов

Юридический инцидент остаётся открытым после первого успешного чтения. Текст
сохраняется как `candidate`, а источник показывается как «Ожидает подтверждения»
и повторно проверяется через 30 минут. Только два последовательных успешных
наблюдения с одинаковым отпечатком документа создают событие `recovery`.
Это правило действует и при совпадении с прежним эталоном. Ошибка между
наблюдениями очищает кандидата; другой текст начинает подтверждение заново.
Неподтверждённое восстановление не увеличивает показатель подтверждённого охвата.
`last_success` при этом обозначает последнее успешное чтение, а не закрытие
инцидента: для подтверждения нужно учитывать статус источника и эталон.

Если подтверждённый текст изменился, второй одинаковый результат создаёт
события восстановления и изменения текста. Последний достоверный эталон
сохраняется до подтверждения. Для остальных типов источников прежнее правило
восстановления не меняется. Формат состояния и идентификаторы источников
сохранены; миграция старого отпечатка страницы не пропускает подтверждение.

Dashboard отдельно перечисляет неподтверждённые юридические источники,
текущую причину и время последней попытки. `legal-document-redirect` и
`legal-browser-document-redirect` означают переход за пределы распознанного
маршрута документа. Эти коды сами по себе не устанавливают причину перехода,
удаление документа или недоступность музыкального сервиса. В уведомлениях
о юридических инцидентах также указано это ограничение.

Диагностика 11 декабря 2026 года: Issues #141, #142 и #152 остаются пробелами
охвата, а не устранёнными сбоями. В [проверке исходной версии #160](https://github.com/alcovaibe/vk-music-export/actions/runs/48689134338/job/149659825937)
все три музыкальных документа получили `legal-document-redirect`; отчёт
производственного состояния от 03:32 UTC подтверждал 5/8 документов, без
эталонов этих трёх источников. Эта доработка исправляет преждевременное
закрытие инцидентов и поясняет диагностику, но не восстанавливает получение
трёх документов. Она не меняет адреса, правила идентификации текста,
политику CI или критерии строгого аудита и не закрывает эти Issues при слиянии.

### Резервный сбор и диагностика просрочек

12 декабря при проверке #165 в 17:01:17 UTC срок двух региональных проверок
Apple для VK Музыки (AM, AZ) был превышен на 60 минут и 5 и 3 секунды
соответственно. Сбор в 17:02:12 UTC устранил просрочки. При опросе раз
в 15 минут ожидание полного часа после окончания сбора давало интервалы
около 75 минут. Новый порог резервного сбора равен 40 минутам в Worker
и в повторной проверке GitHub Actions под блокировкой. Ожидаемое время
до отправки задания составляет 40–55 минут при штатной работе Cron.
Это увеличивает число резервных запусков при пропусках GitHub Cron.
Частота watchdog и пороги предупреждений сохранены. В отчёте выводятся
счётчики по очередям и до 20 самых старых просрочек со сроками в UTC.

Код резервного планировщика сопровождается отдельно.
До этого продолжит действовать прежний интервал резервных запусков.

Пять документов VK с параметром `legal_browser_primary` открываются
сразу в Chrome по исходному публичному адресу. Для них перенаправление
обычного HTTP-клиента раньше могло прервать проверку до запуска Chrome.
Переход на посторонний домен и незавершённая проверка доступа
завершают попытку без подтверждения. Для VK ID и правил API
сохраняется первоначальная HTTP-проверка. Для приёмки нужны фактические
результаты по каждому документу и два совпадающих чтения для восстановления.

### Резервный адрес документа

Монитор открывает основной адрес из `config.json`. При сетевой ошибке, тайм-ауте,
неподтверждённом тексте или затянувшемся переходе на неизвестный путь VK
он один раз проверяет тот же путь на `m.vk.ru`. Для каждой попытки действует
отдельное окно ожидания. При переходе на другой документ, известную страницу
входа, капчу или сторонний домен монитор прекращает проверку.
Обе попытки дают один результат для прежнего идентификатора источника.
Смена домена сохраняет историю, эталон текста и открытые инциденты.

### Проверка адреса VK после загрузки страницы

Между началами проверок пяти документов VK выдерживается минимум
65 секунд с учётом времени, потраченного на другие источники. Если ожидание
выйдет за пределы бюджета сбора, документ останется в очереди без фиктивной
отметки о проверке. Для этих страниц Chrome начинает навигацию в режиме `none`,
даёт странице три секунды на завершение переходов и проверяет готовность
самого текста в течение 45 секунд. Ожидание DOMContentLoaded на трёх
страницах VK Музыки приводило к таймауту до начала чтения. Если Chrome перешёл
на неизвестный путь по HTTPS на vk.com, vk.ru или их мобильных доменах,
монитор ждёт возврата к документу в пределах того же окна. Он опрашивает
только адрес, не читает промежуточную страницу и не открывает ссылки
из параметров. Известные маршруты входа, капчи, других документов
и сторонние домены сразу завершают проверку с ошибкой. Если переход
затянулся, причина уточняется по последнему маршруту (см. ниже).
Адрес проверяется до и после чтения. Переход сбрасывает серию снимков. Все пять страниц, включая
политику конфиденциальности VK, должны дать два одинаковых снимка текста
внутри одной попытки. Для восстановления инцидента нужны ещё и совпадающие
результаты двух отдельных сборов. Режим `legal-audit` остаётся строгим.

### Интерпретация региональных результатов AppGallery

12 декабря 2026 года в публичных ответах для 14 стран и двух приложений
поле ZONE встречалось в списках рекомендаций. У карточки нужного приложения
отдельного подтверждения страны не было. Монитор проверяет прямую запись
detailhiddencard по идентификатору, имени пакета и версии. Он отклоняет
противоречащие стране запроса поля countryCode и regionCode в самой карточке.
Числа btnDisable и nonAdaptType выводятся только для диагностики и не дают
оснований утверждать, что приложение доступно для установки.

В status.json для запросов experimental-zone поле card_observed показывает
получение карточки с версией. Поле region_verified остаётся ложным,
а listing пустым. Старые наблюдения до повторного сбора отражают результат
прежнего обработчика. В сводке версии таких карточек вынесены в отдельную
таблицу. Региональные запросы остаются
экспериментальными и не создают уведомлений о публикации или снятии приложения.


## Диагностика перенаправлений и региональных витрин

### Проверка всех восьми документов

При полном аудите (`--mode legal --dry-run --force`) монитор ставит
три документа VK Музыки первыми. Ранее они постоянно оказывались в конце
серии из пяти открытий. При плановом сборе монитор меняет местами
только обычные проверки из пяти браузерных страниц VK. Музыкальные
документы получают первые свободные места в этой группе. Просроченные
запросы, повторные проверки после первого сбоя, подтверждения и все
остальные источники сохраняют позиции и интервалы. В полном аудите при
паузе от сервера источник остаётся в общем
числе документов. Запрос к нему пропускается, итог строгой проверки
при семи удачных чтениях из восьми будет «7/8, пропущен один».
Строгий аудит завершается с ошибкой при любой недостающей проверке.

Сопоставлять запуски нужно на одном коммите. Сначала проверить строки
`Legal coverage` обоих запусков. В каждом должны быть восемь проверенных
источников без ошибок и пропусков. Затем для каждого ID сравнить
`document-verified`, число блоков и SHA-256. Успехи разных запусков
не складываются. Если отпечаток изменился, требуется проверка текста.
В рабочем отчёте `currently_verified` не включает просроченные проверки,
открытые инциденты и паузы сервера. Поле `confirmed` учитывает сохранённые
эталоны, в том числе неактуальные. Новый текст, ожидающий подтверждения,
не считается текущим эталоном.

Основные адреса правил VK, политики VK и лицензии подписки используют
`vk.ru`. Для пяти страниц с асинхронной загрузкой зафиксирован русский язык
через настройку Chrome `intl.accept_languages`. Для VK ID сохранены настройки
из основной ветки. При сравнении со старым эталоном возможен сигнал о смене
текста из-за языка или оформления страницы. Перед выводами об изменении
условий нужно проверить сам текст. Старые эталоны не сбрасываются.

Для условий и политики VK Музыки используются адреса из
[карточки RuStore](https://www.rustore.ru/catalog/app/com.uma.musicvk).
Правило `music-privacy` требует признаков политики обработки данных
и названия музыкального сервиса в заголовке или начальной части документа.
Одной общей политики VK недостаточно. Для пустого документа браузер
показывает в логе размер HTML и количество элементов body, iframe, script
и main без текста, адресов и значений атрибутов.

### VK и история инцидентов

В ходе проверки PR #180 при прежнем интервале в 30 секунд три страницы
VK Музыки оставались на `/challenge.html`. Минимальный интервал между
началами проверок увеличен до 65 секунд, чтобы снизить частоту обращений.
Ни интервал, ни смена домена не гарантируют доступ к документам.

Пять страниц VK могут использовать одну временную сессию в рамках
одного сбора. После успешного чтения браузер открывает `about:blank`
и подтверждает сброс страницы. Любая ошибка чтения или сброса уничтожает
сессию. Профиль не сохраняется между запусками. VK ID обрабатывается отдельно.

На коммите `195e0446` получены [8/8](https://github.com/alcovaibe/vk-music-export/actions/runs/51862609463/job/160340943219)
и [3/8](https://github.com/alcovaibe/vk-music-export/actions/runs/51862609463/job/160342769563).
Во втором случае проверка браузера возникла уже при первой навигации.
Отдельные профили Chrome и пять адресов на `vk.com` на коммите `8fbf5cdc`
дали [3/8](https://github.com/alcovaibe/vk-music-export/actions/runs/51863953679/job/160345221009)
и [3/8](https://github.com/alcovaibe/vk-music-export/actions/runs/51863953679/job/160347329794).
Проверку доступа нельзя считать прочитанным документом. Для стабильной
работы необходимо, чтобы VK допускал чтение с площадки мониторинга.

К точному пути каждого из пяти документов можно добавить один русский
параметр `lang=0`, `lang=ru` или `lang=ru_RU`. Разрешены обычные якоря
разделов. Лицензия и условия использования музыки остаются разными
документами. Монитор никогда не открывает значение `redirect` и не принимает
его за текст документа. Если промежуточный адрес VK содержит единственную
ссылку возврата на нужный документ, а браузер не вернулся, результатом
будет `legal-browser-document-redirect-return-timeout`. Для других зависших
переходов внутри VK используется `legal-browser-document-redirect-timeout`.
В обоих случаях содержимое промежуточной страницы не читается. После
первого сбоя повтор назначается через 30 минут. Для этих двух таймаутов
после второго, третьего и четвёртого сбоев планируются интервалы 1, 2 и
4 часа, далее 6 часов. Приоритет имеют паузы сервера и бюджет сбора.
Если впервые удалось уточнить старую общую ошибку перенаправления в
уже открытом инциденте как таймаут, очередная проверка назначается через
час. После этого смена одного кода таймаута на другой не обнуляет счётчик.
Для авторизации, капчи и чужого документа ускоренных повторов нет.
При переходе на `/challenge.html`, `/challenge.php`, `/captcha.php` или
`/captcha.html` монитор только ждёт автоматического возврата. Если ожидание
истекло, записывается `legal-browser-challenge` без попытки на другом хосте.

После перехода на приватную очередь в PR #174 рабочий процесс больше не
записывает GitHub Issues. Старые задачи отражают исторические события.
В `status.json` поле `incident` хранит начальную ошибку, а `failure` —
последнюю. Для открытого инцидента `report.json` передаёт боту текущую
ошибку либо `pending-confirmation` после первого успешного чтения.
Новый инцидент и подтверждённое восстановление отправляются в приватную
очередь. Публичные задачи автоматически не закрываются.

### Galaxy Store

При коде 9901 или 9904 с ожидаемой фразой, пакетом и страной монитор один
раз повторяет запрос той же карточки с `Accept-Language: en` вместо русского.
Пакет и `cntyCd` не меняются. Действуют обычные ограничения сетевых
повторов и паузы сервера. Для успеха нужны явное подтверждение страны,
идентификатор пакета в DetailMain и корректная версия. Противоречащие
поля или карточка внутри ответа об ошибке не подтверждают версию.
Локализованные хеши описания и разработчика из повтора не сравниваются.
Если подтвердить карточку не удалось, сохраняется исходная причина
`unresolved`. Если совпали страна, код и нормализованное сообщение с
пакетом в обоих ответах, в поле `failure` добавляется суффикс `-repeated`.
Поле `catalog_repeated` в отчёте показывает совпадение. Этот признак
не меняет время последнего успешного чтения или эталон версии.
Региональные ограничения магазина могут оставаться в силе.

### AppGallery

Для `experimental-zone` проверяется единственная карточка с точным
совпадением пакета и ID. В снимке версии допускается необязательный объект
`appgallery`. Поле `country_echo` содержит код страны из карточки либо пустую
строку. Поля `btnDisable` и `nonAdaptType` сохраняются только для целых
чисел 0–99. Поля рекомендаций игнорируются. При ошибке сохраняется
последняя успешная карточка, но её флаги не выдаются за свежие данные.
В CI полученная экспериментальная карточка даёт notice, ошибка — warning.
Версия в карточке, страна ответа и доступность установки различаются.

Прежние снимки читаются без миграции. Перед откатом на прежний валидатор
нужно сохранить резервную копию архива, в рабочей копии удалить только
поле `appgallery` в `baseline` и `candidate` региональных источников
AppGallery, проверить состояние прежним валидатором и пересобрать отчёты.
Для восстановления из более новых резервных копий под старым кодом
потребуется та же конвертация. Использовать штатную условную запись по ETag.

### Проверка

Из корня репозитория запустить `python3 -m unittest discover -s tools/vk-monitor`.
Для проверки на публичных страницах использовать PR-задания
`legal-live-probe`, `store-live-probe` и четыре `regional-live-probe`.
Итог по документам виден в строке `Legal coverage`, результат повторов
Samsung — в `Galaxy language check`, страна и флаги Huawei — в
`AppGallery detail`. Зелёное завершение CI подтверждает исправность
выполнения, а фактическое покрытие определяется по отчёту.
