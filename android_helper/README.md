# ATH Accessibility Helper

Отдельный APK-помощник для Android Test Helper. Он не изменяет тестируемое
приложение и не требует root: это `AccessibilityService`, которая:

- получает события кликов, долгих нажатий, фокуса, ввода, скролла, смены окон
  и изменения содержимого;
- передаёт `resource-id`, класс, текст, `content description`, границы,
  признак пароля/редактируемости и id окна;
- по запросу отдаёт XML текущей иерархии интерфейса (та же структура, что
  понимает `UiSnapshot`), поэтому `uiautomator dump` не нужен и не конфликтует
  со службой доступности.

События идут на `127.0.0.1:47654` строками JSON. Настольная программа
сама делает `adb forward tcp:47654 tcp:47654`, подключается и при отсутствии
помощника продолжает работать старым способом через `uiautomator dump`.

## Сборка

```powershell
cd android_helper
.\gradlew.bat assembleDebug
```

APK: `build/outputs/apk/debug/AthAccessibilityHelper-debug.apk`.

Готовый APK для установки из AndroidTestHelper хранится в
`prebuilt/AthAccessibilityHelper-1.0.apk`. После пересборки скопируйте новый
APK туда, обновите `versionCode`/`versionName` в `build.gradle` и пересчитайте
`prebuilt/SHA256SUMS.txt`.

## Установка и включение

В AndroidTestHelper выберите устройство и нажмите **«Установить и подключить
помощника»** — APK из `prebuilt/` будет установлен, а служба включена.

Вручную:

```powershell
adb install -r build\outputs\apk\debug\AthAccessibilityHelper-debug.apk
adb shell settings put secure enabled_accessibility_services ru.axelot.athhelper/ru.axelot.athhelper.AthAccessibilityService
adb shell settings put secure accessibility_enabled 1
```

Службу можно также включить вручную в настройках Android:
«Специальные возможности» → «ATH Accessibility Helper».

## Протокол

Сервер помощника слушает только `127.0.0.1:47654`.

- После подключения отправляется `{"type":"hello","protocol":1}`.
- События: `{"type":"event","event":"TYPE_VIEW_CLICKED","eventTime":...,
  "package":...,"class":...,"text":...,"contentDescription":...,
  "resourceId":...,"bounds":[l,t,r,b],"windowId":...,
  "clickable":...,"editable":...,"focused":...,"password":...,
  "scrollContainer":"..."}`.
  `scrollContainer` — id ближайшего прокручиваемого предка элемента (или
  `class|bounds`, если id нет); он нужен, чтобы отличить прокрутку списка от
  настоящего клика по его элементу.
- Запрос иерархии: клиент отправляет `{"type":"dump","id":N}`; помощник
  отвечает `{"type":"snapshot","id":N,"xml":"<hierarchy ...>..."}`.

Пароли служба доступности может отдавать маской; в этом случае значение
восстанавливается по событиям клавиатуры и `getevent`, а при необходимости
можем добавить debug-хук уже в тестируемое приложение.
