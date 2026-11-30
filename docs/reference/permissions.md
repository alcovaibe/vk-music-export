# Разрешения и системные возможности

[Документация](../README.md) · [Раздел](README.md)

Разрешения объявлены в [AndroidManifest.xml](../../app/src/main/AndroidManifest.xml). Их наличие в manifest не означает, что Android запрашивает каждое у пользователя.

| Разрешение | Назначение |
| --- | --- |
| INTERNET, ACCESS_NETWORK_STATE | Запросы ВК, медиа, обновления и состояние сети |
| POST_NOTIFICATIONS | Системные уведомления на Android 13+; фактическая видимость зависит от разрешения и настроек Android |
| FOREGROUND_SERVICE, FOREGROUND_SERVICE_DATA_SYNC | Совместимые фоновые операции и обработка данных |
| FOREGROUND_SERVICE_MEDIA_PLAYBACK | Фоновое воспроизведение |
| RUN_USER_INITIATED_JOBS | Пользовательские передачи данных на поддерживаемых API |
| REQUEST_INSTALL_PACKAGES | Передача APK встроенного обновлятора системному установщику; установка требует действий пользователя |
| WAKE_LOCK | Поддержание выполнения активных операций в пределах правил Android |

Общая музыка публикуется через MediaStore. Приложение не запрашивает MANAGE_EXTERNAL_STORAGE; владение URI и целостность файла проверяются отдельно. Маршрутизацией аудио и системными медиакнопками управляет Android через media session.

[Данные и доступ](../policies/privacy.md) · [Фоновая работа](../development/background-work.md)
