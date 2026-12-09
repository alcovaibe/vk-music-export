# Резервный планировщик VK Monitor

Worker запускается только по Cron Trigger `*/15 * * * *` (UTC); домен и HTTP-маршруты не нужны. Код — нативный JavaScript ES modules, без сборки и внешних зависимостей.

## Подключение (после слияния PR)
1. Создать приватное GitHub App без webhook, установить только в `alcovaibe/vk-music-export`. Права репозитория: Actions read/write, Contents read; Metadata read автоматически. Не выдавать Issues/Contents write.
2. Создать Actions repository variable `VK_MONITOR_FALLBACK_ACTOR` со значением фактического app slug + `[bot]`. Не токен. Ручной dispatch режима fallback не считается автоматическим.
3. Создать Worker `vk-monitor-scheduler`, загрузить содержимое scheduler.mjs как ES module. В Variables and Secrets задать `GITHUB_APP_ID`, `GITHUB_INSTALLATION_ID`, секрет `GITHUB_APP_PRIVATE_KEY`. GitHub PEM при необходимости преобразовать локально: `openssl pkcs8 -topk8 -nocrypt -in github-app.pem -out github-app-pkcs8.pem`. Секрет не коммитить и не передавать в чат.
4. Отключить workers.dev и preview URL, не добавлять домен, включить Workers Logs. Добавить Cron Trigger. Проверить журналы и Actions. Не включать Worker до появления переменной и слияния PR.
5. Если scheduler.json ещё отсутствует, Worker может инициировать bootstrap fallback; старые данные мигрируют при следующем сборе.
6. Для отключения удалить Cron Trigger (при необходимости отозвать ключ App). Для отката старого формата состояния нужна отдельная миграция: предыдущая версия строго проверяла поля ops. Не откатывать старый код поверх новой схемы без проверки.

## Поведение
GitHub Cron остаётся основным. Worker каждые 15 минут читает компактный scheduler.json и состояние запусков. При отсутствии автоматического сбора 60 минут и активных/недавних запусков отправляет workflow_dispatch fallback. Под общей блокировкой состояния GitHub повторно проверяет возраст и пропускает лишний fallback. Независимый watchdog запускается резервно, если последний запуск старше часа и монитор не занят. Если GitHub полностью недоступен, Worker фиксирует ошибку в Logs, но не может выполнить Python-мониторинг. Пропущенные GitHub Cron видны отдельно в dashboard; last_scheduled — последний успешный автоматический сбор независимо от источника. Ручной запуск не обновляет last_scheduled. Пороги Watchdog 90/180 минут сохранены. Повторный запуск Watchdog автоматически закроет инфраструктурное Issue только при здоровом состоянии. GitHub concurrency допускает отмену ожидающих jobs при конкуренции; это не FIFO, повторные проверки компенсируют пропуски.

Тест: `node --test tools/vk-monitor/cloudflare/scheduler.test.mjs`; Python: `python3 -m unittest discover -s tools/vk-monitor -p 'test_*.py'`.

Документация: https://developers.cloudflare.com/workers/configuration/cron-triggers/ ; https://docs.github.com/en/rest/actions/workflows ; https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app .
