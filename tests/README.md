# Регрессионные тесты Z-Mod

Тесты запускаются на Linux при изменении конфигов, генератора или тестов в PR.
GitHub Actions публикует сводку по группам. Один job выполняет проверки
без MCU, сборки прошивок и загрузки артефактов.

## Матрица и исходники

| Профили | Родной Klipper в FF/main | Форк Z-Mod |
|---|---|---|
| AD5M и AD5M Pro, каждый с датчиком наличия либо движения филамента | 11, `stock/opt/klipper/klippy` | `zmod_klipper/main` (14) |
| AD5X | 12, `stock5x/usr/prog/klipper/klippy` | `zmod_klipper/main` (14) |
| Creator 5 и Creator 5 Pro | 12, `stockc5pro/usr/prog/klipper/klippy` | `zmod_klipper_c5/main` |

Для каждого из семи профилей проверяются родной экран и режим без него,
родной Klipper и форк Z-Mod, EN и RU. Всего 56 сочетаний.

Корневые и аппаратные конфиги берутся из `zmod/Native_firmware/config`.
AD5M и AD5M Pro используют архив `ff5m` и свои правила выбора конфигов
Z-Mod. C5 и C5 Pro используют общий архив `creator5pro`. Отдельных
заводских снимков AD5M Pro и C5 в этом каталоге нет.

`csv/Make.sh` генерирует конфиги из текущей версии base во временном
каталоге. KAMP, `shell.cfg`, `moonraker.conf` и недостающие файлы
добавляются из веток `1.7` репозиториев `z_ff5m`, `z_ad5x` и
`z_c5pro`. SHA всех зависимостей выводятся в лог.

## Организация тестов

| Группа | Проверки |
|---|---|
| config | Реальные `check_link` и блоки `fix_config.sh`, порядок и дубли вложенных include, переходы по каждому параметру, миграция, повторное применение, выбор Klipper на C5, подмены файлов и ссылки модулей родного Klipper |
| macros | Загрузка и компиляция шаблонов |
| start_print, start_options, heating | Передача параметров, последовательность подготовки и нагрева |
| cancel_print | Шаблоны отмены и завершения печати |
| mesh, mesh_chain, kamp | MESH_TEST 0–4, автонастройка Z-offset и геометрия KAMP |
| chamber | M191 на C5 Pro без родного экрана |
| execution | Вложенные команды через GCodeDispatch, PAUSE/RESUME и CANCEL_PRINT, START_PRINT на AD5M/Pro с ошибкой нагрева и повторным стартом, M191, Z-offset, глобальные переменные, блокировки при печати и паузе, команды IFS, смены инструмента и AFC |

Shell-фрагменты запускаются в отдельном пространстве имён Linux через
Bubblewrap. Операции с конфигами и ссылками идут во временном каталоге.
Целиком загрузочные скрипты не запускаются. Подмены родных модулей
применяются к копиям соответствующих деревьев FF.

Стенд запускает реальный парсер, макродвижок, диспетчер, `pause_resume`,
`save_variables`, `zmod` и проверяемые операции AFC. Для выбранных
команд проверяется `rename_existing` при подключении. Стенд имитирует
реактор, ввод-вывод оборудования, операции SD и внешние вызовы.
Проверка ошибки ожидания температуры использует отказ команды
`TEMPERATURE_WAIT`. Она проверяет остановку вложенных макросов при
ошибке, а отмена из-под G-code mutex, полный запуск Klipper и связь
с MCU пока требуют отдельных сценариев.

В логе есть результат каждого сочетания. Неприменимые проверки
помечаются SKIP. Добавляй сценарий в существующую группу или регистрируй
новый класс в `GROUPS` в `test_regression.py`.

## Сценарии с save_variables и цепочки

В каждом файле тестов можно объявить `SCENARIOS` — пары имени и словаря
начальных значений save_variables. Каждый сценарий выполняется независимо
для каждого сочетания матрицы. В отчёте видны имя и значения сценария.
`start_options_test.py` проверяет параметры начала печати (print_leveling,
use_kamp, disable_priming, clear, disable_skew, mesh_test, load_zoffset,
force_md5, check_md5). Отсутствующие параметры используют исходные
значения стенда и штатные Jinja default; это не полный перебор всех сочетаний.

`mesh_chain_test.py` выполняет _MESH_TEST, _MESH_PROBE, _MESH_COMPARE и
вложенные макросы через реальный GCodeDispatch соответствующего Klipper.
Команды оборудования явно ограничены списками external/boundaries;
неизвестная команда вызывает ошибку. PROBE, LOAD_CELL_TARE и переход к KAMP
в этом сценарии — границы симуляции, а не выполненная механика.
SET_GCODE_VARIABLE использует реальный обработчик макроса. Проверяется
прекращение цепочки при ошибке и сброс переменной temp_z_offset. Группа
execution сохраняет переменные штатным save_variables во временный файл.

Итоговый отчёт содержит инвентаризацию всех загруженных gcode_macro
по сочетаниям: где макрос определён, отрендерен отдельно и выполнен
в цепочке. Пока это информационный отчёт, а не требование 100% покрытия.
Успешное выполнение не доказывает проверку всех ветвей или реальной механики.
Планирование delayed_gcode, проверка всех rename_existing и полный
запуск Klipper с MCU остаются отдельными задачами.

## Локальный запуск

Из корня base на Linux с Bubblewrap, Python 3.11 для Klipper и
Python 3.12 для генерации:

```sh
mkdir -p .test-deps
for repo in z_ff5m z_ad5x z_c5pro; do
    git clone --depth 1 --branch 1.7 "https://github.com/ghzserg/$repo.git" ".test-deps/$repo"
done
for repo in FF zmod zmod_klipper zmod_klipper_c5; do
    git clone --depth 1 --branch main "https://github.com/ghzserg/$repo.git" ".test-deps/$repo"
done
python3.11 -m pip install 'Jinja2==3.1.6' 'requests>=2.31,<3'
python3.11 tests/test_regression.py
```

`ZMOD_GENERATOR_PYTHON` задаёт путь к интерпретатору генератора
(по умолчанию `python3.12`). Родной парсер AD5M использует
`readfp`, удалённый в Python 3.12.
`ZMOD_TEST_DEPS` задаёт каталог с готовыми checkout.
`ZMOD_TEST_LANGS=en` оставляет один язык.
`python3.11 tests/test_regression.py config execution` запускает выбранные
группы.
