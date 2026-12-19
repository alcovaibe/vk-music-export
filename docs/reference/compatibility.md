# Совместимость Android

[Документация](../README.md) · [Раздел](README.md)

## Исходный код и опубликованный APK

Исходный код собирается с minSdk 29, targetSdk 36 и compileSdk 37.2. Поддержка конкретного APK определяется его manifest и `build-info.json`. Новые исходники не изменяют ограничения ранее выпущенного APK.

| API | Версия Android | Транспорт скачивания и проверки дубликатов |
| --- | --- | --- |
| 29–33 | 10–13 | Foreground service типа dataSync |
| 34–37 | 14–17 | User-initiated data transfer job |

Плеер использует отдельный mediaPlayback service. Чтение своей библиотеки и обслуживание сохранённых файлов имеют собственные сервисы; общая таблица не заменяет их контрактов.

## Проверки

Матрица CI включает API 29–37.0 и отдельные проверки Android 17 QPR2 (37.2): interface, updater и R8 playback. Синтетический CI не подтверждает реальный вход и особенности OEM-прошивки. Для обновления нужен совместимый minSdk, более новый versionCode и тот же сертификат.

[Разрешения](permissions.md) · [Сборка](../development/build.md) · [Приёмка](../testing/device-acceptance.md) · [История внедрения API 29](../audits/implementation/android-api29-compatibility-2026-11-07.md)
