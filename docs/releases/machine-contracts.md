# Машинные контракты документации

[Документация](../README.md) · [Раздел](README.md)

| Путь | Кто использует | Правило изменения |
| --- | --- | --- |
| [updates/android.json](../updates/android.json) | UpdateProtocol и проверки публичного канала | Сверить с опубликованным APK; доставка отдельным PR |
| [release-acceptance/current.json](../release-acceptance/current.json) | release_gate и release evidence | Только фактические результаты того же APK; не переносить принятие на другую сборку |
| [release-requests](../release-requests/) | promote-owner-release | Запрос с ограниченным сроком и точными Git-объектами; исторические хеши не менять |

[Процедура приёмки](../release-acceptance/PROCEDURE.md) остаётся по прежнему адресу. JSON содержит рабочие данные автоматизации, а не учебные примеры. Добавление документации не изменяет канал, статус приёмки, versionCode или опубликованный APK.
