"""Контроль целостности файла и запрет продолжения после ошибки."""
from harness import MatrixCase


class Md5Test(MatrixCase):
    SCENARIOS = tuple((f"result_{code}", {"check_md5": code}) for code in range(9))

    def runTest(self):
        m = self.macros()
        code = m.variables["check_md5"]
        commands = m.render("CHECK_MD5", FILENAME="test.gcode", DELETE="True")
        self.assertEqual(commands[0], "SAVE_VARIABLE VARIABLE=check_md5 VALUE=0")
        self.assertIn('RUN_SHELL_COMMAND CMD=check_md5 PARAMS="test.gcode True"', commands)
        self.assertEqual(commands.count("_CHECK_MD5"), 30)
        self.assertEqual(commands.count("ZLOAD_VARIABLE"), 31)
        self.assertEqual(commands[-1], '_FINAL_CHECK_MD5 FILENAME="test.gcode"')
        for filename in ("unzip/test.gcode", "3mf_print/test.gcode"):
            self.assertEqual(m.render("CHECK_MD5", FILENAME=filename), [])
        self.assertEqual(m.render("CHECK_MD5", FILENAME=""),
                         ["SAVE_VARIABLE VARIABLE=check_md5 VALUE=0"])
        self.assertEqual(m.render("_CHECK_START_PRINT", FILENAME="test.gcode"),
                         ['RUN_SHELL_COMMAND CMD=check_start_print PARAMS="test.gcode"'])
        self.assertEqual(m.render("_CHECK_MD5"), ["G4 P1000"] if code == 0 else [])
        reject = code in (0, 1, 2, 6, 7)
        final = m.render("_FINAL_CHECK_MD5", FILENAME="test.gcode")
        self.assertEqual("CANCEL_PRINT" in final, reject)
        self.assertEqual("_FINAL_STOP_MD5" in final, reject)
        reason = ("Проверка MD5 завершилась с ошибкой. Печать отменена." if self.lang == "ru"
                  else "MD5 check failed. Print canceled.")
        if reject:
            with self.expect_command_error(m.error, reason, "_FINAL_STOP_MD5"):
                m.render("_FINAL_STOP_MD5")
            with self.expect_command_error(m.error, reason, "_FINAL_STOP_MD5"):
                m.host.execute('_FINAL_CHECK_MD5 FILENAME=test.gcode\n_CHECK_MD5',
                               external={"RESPOND", "G4"}, boundaries={"CANCEL_PRINT"})
            self.assertEqual(m.host.trace[-1][1], "_FINAL_STOP_MD5")
            self.assertEqual(sum(name == "CANCEL_PRINT" for _, name, _ in m.host.trace), 1)
            self.assertNotIn("_CHECK_MD5", [name for _, name, _ in m.host.trace])
        else:
            trace = m.host.execute("_FINAL_CHECK_MD5 FILENAME=test.gcode\n_CHECK_MD5",
                                   external={"RESPOND", "G4"}, boundaries={"CANCEL_PRINT"})
            self.assertNotIn("CANCEL_PRINT", [name for _, name, _ in trace])
            self.assertIn("_CHECK_MD5", [name for _, name, _ in trace])
