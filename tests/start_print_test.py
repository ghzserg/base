"""Начало печати и передача переменных."""
import re

from harness import MatrixCase


class StartPrintTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        start = m.render("START_PRINT", BED_TEMP=60, EXTRUDER_TEMP=210, FORCE_KAMP=1)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=zbed_temp VALUE=60.0", start)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=zextruder_temp VALUE=210.0", start)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=zforce_kamp VALUE=True", start)
        self.assertLess(start.index("_START_PRINT"), start.index("_USER_START_PRINT"))
        # Исполняем реальные присваивания из START_PRINT до вызова _START_PRINT.
        for line in start[:start.index("_START_PRINT")]:
            match = re.fullmatch(
                r"SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=(\w+) VALUE=(.*)",
                line)
            if match:
                m.host.set_variable("_START_PRINT", *match.groups())
        values = dict(p["gcode_macro _START_PRINT"])
        self.assertEqual(values["zbed_temp"], 60.0)
        self.assertEqual(values["zextruder_temp"], 210.0)
        self.assertIs(values["zforce_kamp"], True)
        with self.assertRaisesRegex(m.error, r"^Unable to parse 'not_a_literal' as a literal"):
            m.host.set_variable("_START_PRINT", "zbed_temp", "not_a_literal")
        with self.assertRaisesRegex(m.error, r"^Unknown gcode_macro variable 'unknown_variable'$"):
            m.host.set_variable("_START_PRINT", "unknown_variable", "1")
        self.assertEqual(p["gcode_macro _START_PRINT"], values)
        main = m.render("_START_PRINT")
        wait = next(line for line in main if line.startswith("_WAIT_TEMP "))
        self.assertLess(main.index("M140 S60.0"), main.index(wait))
        self.assertLess(main.index(wait), main.index("_RESTORE_MOTION_LIMITS"))
        self.assertIn("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0", m.render("_START_MESH"))

        # Предварительная проверка устанавливает флаг текущей печати.
        for filename in ("regression.gcode", "unzip/regression.gcode", "3mf_print/regression.gcode"):
            p["virtual_sdcard"]["file_path"] = filename
            for force in (0, 1):
                for checked in (0, 1, 2):
                    with self.subTest(filename=filename, force_md5=force, check_md5=checked):
                        m.variables["force_md5"] = force
                        m.variables["check_md5"] = checked
                        commands = m.render("_START_PRINT")
                        self.assertEqual(commands.count("CHECK_MD5 DELETE=True"),
                                         int(not filename.startswith("unzip/") and force == 1
                                             and (checked == 0 or filename.startswith("3mf_print/") and checked == 1)))
