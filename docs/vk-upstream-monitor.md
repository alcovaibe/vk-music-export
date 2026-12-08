# VK Upstream Monitor

Independent GitHub Actions public-signal monitoring. No APK modifications, user analytics, VK credentials or media downloads.

## Sources and schedule

The workflow starts at minute 13 and 43 UTC each hour. Source intervals are in [config.json](../tools/vk-monitor/config.json). Public signals: VK API unauthenticated error envelope (expected error 5), login and VK ID edge reachability, relevant public schema files, SDK tags and public documentation/rules text fingerprints. SDK tags do not establish the version of the mobile app distributed by VK. HTML fingerprints can be noisy; access restrictions, bot challenges and timeouts are not proof that VK changed its protocol.

First successful observation initializes a baseline. Two identical successive changed observations confirm a change; two matching failures open an availability incident. Pending observations are rechecked on the next scheduled run. An availability incident is closed automatically after a successful observation. Change issues remain open for developer review. Existing bot issues are reused; duplicate event comments are suppressed. No raw HTML, API bodies or credentials are retained. The state branch is created as an orphan, contains only state.json and stores public hashes, error categories, timestamps and schema file names. Do not edit it manually.

## Enable and receive alerts

1. Merge the reviewed PR into main. In Actions > VK upstream monitor > Run workflow, choose main and run once to initialize state.
2. On the repository, select Watch > Custom > Issues (or All Activity). In GitHub notification settings enable email and/or GitHub Mobile. Notifications are governed by GitHub settings; a successful baseline run does not send an issue.
3. Review subsequent workflow runs and issues with the prefix [VK Monitor]. Availability alerts describe the runner's public observation, not confirmed service-wide failure.
4. Use the linked source and component to investigate. Close a change issue after manual review. Do not automatically modify the application in response.

GitHub Actions schedules are best effort and may be disabled after 60 days of inactivity in a public repo. Issues and contents write permission is required only on trusted main schedule/manual jobs. PR jobs run offline tests with read permissions. No external paid services or stored VK secrets are required. No artifacts are uploaded.

## Local verification

From repo root: `python3 -m unittest discover -s tools/vk-monitor -p 'test_*.py'`.
Optional public read-only dry run: `python3 tools/vk-monitor/monitor.py --state /tmp/vk-monitor-test.json --force --dry-run`. This does not write state or issues.

## Limitations and future extension

The public API error check is not a full login or music contract test; public schema does not describe every internal method. The existing PublicDeviceAuthProbeTest remains a separate opt-in check and is not enabled automatically. Authenticated read-only contract tests require a separately agreed authorized test setup; never store user access tokens or account data in this public state branch. No Telegram bot is configured. This first version watches SDK tags, not mobile distribution release feeds.
