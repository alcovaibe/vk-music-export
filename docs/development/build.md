# Сборка и проверки

[Документация](../README.md) · [Раздел](README.md)

## Требования

| Компонент | Значение |
| --- | --- |
| Android minSdk | 29 |
| Android targetSdk | 36 |
| Android compileSdk | 37.1 |
| JDK для Gradle | 21 |
| Java bytecode | 17 |
| Android build-tools | 36.0.0 |

Источники требований: [app/build.gradle.kts](../../app/build.gradle.kts), [версии зависимостей](../../gradle/libs.versions.toml), [Gradle wrapper](../../gradle/wrapper/gradle-wrapper.properties). Установите Android SDK, настройте `ANDROID_HOME` или локальный `sdk.dir`, примите лицензии SDK. Нужен доступ к Google Maven и Maven Central.

## Linux и macOS

Из корня клонированного репозитория:

```sh
sdkmanager 'platforms;android-37.1' 'build-tools;36.0.0' platform-tools
python3 tools/check-docs.py
python3 -m unittest discover -s tools -p 'test_*.py'
./gradlew --dependency-verification strict testDebugUnitTest lintDebug lintRelease assembleDebug assembleRelease assembleDebugAndroidTest
```

Debug APK: `app/build/outputs/apk/debug/app-debug.apk`. Для установки локальной debug-сборки используйте отдельный эмулятор: её подпись отличается от опубликованного APK. Сборка `assembleRelease` без ключа не подтверждает пригодность APK для обновления установленной релизной версии.

## Windows

Установите JDK 21, Android SDK и Python 3. Команды PowerShell из корня проекта:

```powershell
python tools/check-docs.py
python -m unittest discover -s tools -p 'test_*.py'
.\gradlew.bat --dependency-verification strict testDebugUnitTest lintDebug lintRelease assembleDebug assembleRelease assembleDebugAndroidTest
```

Для SDK используются те же platform/build-tools, что в таблице выше; локальные пути SDK и ключей в Git не включаются.

## Проверки на эмуляторе

На одноразовом AVD нужного API, после успешной сборки:

```sh
./gradlew --dependency-verification strict connectedDebugAndroidTest
python3 tools/verify-instrumentation.py app/build/outputs/androidTest-results/connected
```

Проверяйте отчёты JUnit, а не только код завершения Gradle. Матрица и ограничения тестов описаны в [автоматических проверках](../testing/automated.md). Для подписанного RC используйте [процедуру выпуска](../releases/build-and-sign.md).

## Если сборка не проходит

Проверьте JDK, наличие SDK 37.1, доступ к репозиториям и вывод `tools/gradle_preflight.py`. Ошибка dependency verification требует проверки происхождения зависимости; автоматическое принятие нового checksum недопустимо. Порядок изменения lock/checksum приведён в [зависимостях](dependencies.md).
