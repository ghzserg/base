"""Проверка локализации отдельно от аппаратной матрицы."""
from collections import Counter
import csv
import re

from jinja2 import nodes

from harness import BASE, KlipperHost, MatrixCase, klipper_dir
from module_color_test import ModuleColorTest


LANGUAGES = ("en", "ru", "de", "fr", "it", "es", "ja", "ko", "zh", "pt", "cs", "tr")


class TranslationTest(MatrixCase):
    def runTest(self):
        # Все исходные варианты CFG генерируются Make.sh, включая шесть
        # вариантов GLOBAL. Для синтаксиса достаточно одного реального
        # Jinja-движка Klipper; аппаратная матрица проверяется отдельно.
        root = self.context.generated
        reference = root / "en"
        translated = root / self.lang
        paths = sorted(reference.glob("*.cfg"))
        self.assertTrue(paths, "Нет сгенерированных конфигов")
        self.assertEqual({p.name for p in paths},
                         {p.name for p in translated.glob("*.cfg")})
        host = KlipperHost(klipper_dir(self.profile, True))
        reader = host.configfile.ConfigFileReader()
        with (BASE / "csv" / (self.lang + ".csv")).open(encoding="utf-8") as source:
            translations = {row[0].strip(): row[1].strip()
                            for row in csv.reader(source, delimiter=";") if len(row) >= 2}
        count = 0
        for path in paths:
            original = reader.build_fileconfig(path.read_text(), str(path))
            target = translated / path.name
            config = reader.build_fileconfig(target.read_text(), str(target))
            self.assertEqual(config.sections(), original.sections(), str(target))
            if path.name == "base.cfg":
                for key in ("started", "cached", "missing", "verified", "mismatch", "deleted", "failed", "unsupported"):
                    option = "md5_" + key
                    before = original.get("zmod", option, raw=True)
                    after = config.get("zmod", option, raw=True)
                    self.assertEqual(after, translations[before], option)
                    self.assertEqual(Counter(re.findall(r"\{\w+\}", before)),
                                     Counter(re.findall(r"\{\w+\}", after)), option)
            env = host.macro.PrinterGCodeMacro(host.section(config, "printer")).env
            for section in original.sections():
                self.assertEqual(config.options(section), original.options(section), section)
                for key in original.options(section):
                    if key != "gcode" and not key.endswith("_gcode"):
                        continue
                    before = original.get(section, key, raw=True)
                    after = config.get(section, key, raw=True)
                    # Не сравниваем текст перевода, но переменные шаблона
                    # не должны пропасть или получить другое имя.
                    tree = env.parse(after, name=f"{target.name}:{section}/{key}", filename=str(target))
                    self.assertEqual(
                        Counter((node.name, node.ctx) for node in tree.find_all(nodes.Name)),
                        Counter((node.name, node.ctx) for node in env.parse(before).find_all(nodes.Name)),
                        f"{target.name}: {section}/{key}")
                    cache = self.context.compiled_templates[b"translation-syntax"]
                    if after not in cache:
                        cache[after] = env.compile(tree)
                    count += 1
        self.assertGreater(count, 0)
        print(f"{self.lang}: проверено {count} шаблонов в {len(paths)} CFG", flush=True)


class RussianMessagesTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        if self.profile.repo == "z_ff5m":
            m.host.set_variable("_START_PRINT", "zbed_temp", "60.0")
            m.host.set_variable("_START_PRINT", "zextruder_temp", "210.0")
            m.variables["mesh_test"] = 1
            for delta, direction in ((-0.8, "НИЖЕ минимума карты стола"),
                                     (0.8, "ВЫШЕ карты стола")):
                m.set_probe(delta)
                reason = (f"WARNING: Последний probe {direction} на 0.700 мм! "
                          "Используйте SAVE_ZMOD_DATA MESH_TEST=2 для автоматического запуска KAMP при ошибке")
                with self.expect_command_error(m.error, reason, "_MESH_COMPARE"):
                    m.render("_MESH_COMPARE")
            m.variables["mesh_test"] = 3
            with self.expect_command_error(
                    m.error, "ВНИМАНИЕ: Последний probe ПРЕВЫШАЕТ сохранённое значение на 0.8000 мм! "
                    "Используйте SAVE_ZMOD_DATA MESH_TEST=4 для автоматического запуска KAMP при ошибке",
                    "_TEST_POINT"):
                m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset)
            # Русское сообщение проверяется настоящим Python CHECK_MD5.
            from md5_file_test import Md5FileTest
            md5 = Md5FileTest(self.context, self.profile, self.lang, self.screen, self.new)
            md5.check_macros()
            m.printer["configfile"]["settings"]["virtual_sdcard"] = {"path": "/test/"}
            with self.expect_command_error(m.error, "Ошибка! Имя файла не указано.", "_ZSDCARD_PRINT_FILE"):
                m.render("_ZSDCARD_PRINT_FILE")
            m.variables.update(disable_priming=0)
            m.variables.pop("clear", None)
            self.assertTrue(any("Алгоритм очистки линией: LINE_PURGE" in c
                                for c in m.render("GET_ZMOD_DATA")))
        elif self.profile.repo == "z_ad5x":
            m.printer["zmod_ifs"] = {"available": False}
            m.printer["virtual_sdcard"]["is_active"] = False
            for state, reason in (("printing", "Остановите печать перед калибровкой"),
                                  ("standby", "Нужен IFS")):
                m.printer["print_stats"]["state"] = state
                with self.expect_command_error(m.error, "IFS_PURGE_TEST: " + reason, "IFS_PURGE_TEST"):
                    m.render("IFS_PURGE_TEST", FROM=1, TO=2)
        else:
            with self.expect_command_error(m.error, "Недопустимая температура камеры: 60.0",
                                           "_T_HEATER"):
                m.render("_T_HEATER", TEMP=50, WAIT=1, MIN_TEMP=60)


class RussianColorTest(ModuleColorTest):
    # Реальный Python с RU; общие алгоритмы уже проверены на EN.
    def check_assignment(self, module, color):
        color.file_colors = [(0, "#FF0000", "PLA")]
        tools = [2]
        messages = []
        color.get_auto_tool_assignments(
            None, tools, [{"ID": "1", "HEX": "FF0000", "Material": "PLA"}], messages, False)
        self.assertEqual(tools, [1])
        self.assertEqual(messages, ["// Автоназначение: T0 назначен слоту 1"])

    def check_ad5x(self, host, module, color, work):
        self.assertEqual(color.lang, "ru")

    def check_ifs(self, host, cfg, color, package, module_path, work):
        # Здесь нет отдельных языковых ветвей для разбора F13.
        pass

    # check_c5 родительского класса проверяет реальные русские исключения
    # занятой каретки и некорректного состояния датчиков.
