# Зависимости и источники

[Документация](../README.md) · [Раздел](README.md)

Зависимости закреплены версиями, lock-файлом и SHA-256; Actions — полными SHA. Обновления сопровождаются проверкой источников, изменением lock/checksum и SBOM/SCA. Обычный CI не генерирует доверенные checksum автоматически. Исправления уязвимостей classpath инструмента lint заданы отдельно в `app/build.gradle.kts` и не означают добавления этих библиотек в APK.

Лицензии и обязательные уведомления зависимостей сохраняются в [THIRD_PARTY_NOTICES.md](../policies/third-party-notices.md), [NOTICE](../../NOTICE) и ресурсах APK. Полезные первичные источники для сопровождения:

- [Общие медиафайлы Android](https://developer.android.com/training/data-storage/shared/media), [UIDT](https://developer.android.com/develop/background-work/background-tasks/uidt), [Custom Tabs](https://developer.chrome.com/docs/android/custom-tabs).
- [Схемы API ВК](https://github.com/VKCOM/vk-api-schema); наличие схемы объекта не гарантирует доступность музыкального метода.
- [AIMP VK: контракт поиска аудио](https://github.com/ArtemIzmaylov/aimp_VK/blob/main/AIMP.VK.Core.pas).
- [Нативный обмен музыкального доступа](https://github.com/vodka2/vk-audio-token); это технический источник исследования, не обещание совместимости сервера.
- Источники исправлений classpath lint: [Apache Commons](https://svn.apache.org/repos/infra/websites/production/commons/content/proper/commons-lang/security.html), [Apache HttpClient](https://www.openwall.com/lists/oss-security/2020/10/08/4/), [Bouncy Castle](https://www.bouncycastle.org/resources/new-release-bouncy-castle-java-1-85/).

Kotlin, Compose Compiler и плагин сериализации используют общую версию `kotlin`
из `gradle/libs.versions.toml`. Прямое сопоставление Compose через `useModule`
передаёт запрошенную версию без подмены. AGP со встроенным Kotlin выравнивает
KGP по объявленным Kotlin-плагинам; отдельный `org.jetbrains.kotlin.android`
не применяется. См. [встроенный Kotlin в AGP](https://developer.android.com/build/migrate-to-built-in-kotlin)
и [миграцию Compose Compiler](https://kotlinlang.org/docs/compose-compiler-migration-guide.html).

При обновлении Kotlin нужно разрешить и проверить зависимости как обычной
сборки, так и `-Pr8PlaybackCheck=true`: часть classpath тестов release
появляется только во втором режиме. Совместимый с AGP отдельный classpath
`kotlinAbiValidationCompatClasspath` сохраняет собственную версию компилятора.

Kotlin остаётся на 2.4.21: стабильный CodeQL 2.27.6 поддерживает Kotlin
1.8.0–2.4.2x и отвергает компилятор 2.5.0. См.
[поддерживаемые языки CodeQL](https://codeql.github.com/docs/codeql-overview/supported-languages-and-frameworks/).
В Dependabot временно отложены minor/major обновления Compose Compiler и
плагина сериализации, которые меняют общую версию Kotlin. Patch-обновления
остаются доступны. После появления поддержки в стабильном CodeQL нужно снять
эти два ограничения и обновить Kotlin, плагины, lockfile и контрольные суммы
вместе. Переход на новый Compose BOM проверяется отдельно. SCA и уведомления
об уязвимостях остаются включены; исправления требуют той же полной проверки.

Compose BOM обновляется вместе с lockfile всех debug/release classpath,
включая instrumentation и unit-тесты. Новые версии Android-артефактов и
метаданных BOM должны присутствовать в `gradle/verification-metadata.xml`;
изменение одного каталога версий не завершает обновление.
