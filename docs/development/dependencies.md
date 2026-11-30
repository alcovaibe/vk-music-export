# Зависимости и источники

[Документация](../README.md) · [Раздел](README.md)

Зависимости закреплены версиями, lock-файлом и SHA-256; Actions — полными SHA. Обновления сопровождаются проверкой источников, изменением lock/checksum и SBOM/SCA. Обычный CI не генерирует доверенные checksum автоматически. Исправления уязвимостей classpath инструмента lint заданы отдельно в `app/build.gradle.kts` и не означают добавления этих библиотек в APK.

Лицензии и обязательные уведомления зависимостей сохраняются в [THIRD_PARTY_NOTICES.md](../policies/third-party-notices.md), [NOTICE](../../NOTICE) и ресурсах APK. Полезные первичные источники для сопровождения:

- [Общие медиафайлы Android](https://developer.android.com/training/data-storage/shared/media), [UIDT](https://developer.android.com/develop/background-work/background-tasks/uidt), [Custom Tabs](https://developer.chrome.com/docs/android/custom-tabs).
- [Схемы API ВК](https://github.com/VKCOM/vk-api-schema); наличие схемы объекта не гарантирует доступность музыкального метода.
- [AIMP VK: контракт поиска аудио](https://github.com/ArtemIzmaylov/aimp_VK/blob/main/AIMP.VK.Core.pas).
- [Нативный обмен музыкального доступа](https://github.com/vodka2/vk-audio-token); это технический источник исследования, не обещание совместимости сервера.
- Источники исправлений classpath lint: [Apache Commons](https://svn.apache.org/repos/infra/websites/production/commons/content/proper/commons-lang/security.html), [Apache HttpClient](https://www.openwall.com/lists/oss-security/2020/10/08/4/), [Bouncy Castle](https://www.bouncycastle.org/resources/new-release-bouncy-castle-java-1-85/).
