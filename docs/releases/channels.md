# Версии и каналы

[Документация](../README.md) · [Раздел](README.md)

`versionName` задаёт пользовательскую версию в [version.properties](../../version.properties). `versionCode` определяет порядок Android-обновлений; опубликованный номер нельзя переиспользовать. Окончательные значения берутся из APK и `build-info.json`, а не из названия ветки.

| Сущность | Назначение |
| --- | --- |
| Debug APK | Локальная разработка и CI; не обновляет релизную установку с другим сертификатом |
| RC / prerelease | Предварительный подписанный выпуск; требует собственной проверки |
| Stable / Latest | Публичный стабильный выпуск по процедуре продвижения |
| Манифест обновлятора | Отдельный JSON в main; публикация Releases не означает, что PR канала уже слит |

Проверьте версию, minSdk, сертификат, размер и SHA-256 точного APK. Наличие функции в main не означает её присутствие в установленном APK. Текущие публичные версии смотрите в [Releases](https://github.com/alcovaibe/vk-music-export/releases), актуальность манифеста проверяет [Update channel consistency](../../.github/workflows/update-channel-check.yml).

[Подпись и RC](build-and-sign.md) · [Stable и восстановление](stable-and-recovery.md)
