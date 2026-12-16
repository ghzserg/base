"""Контроль состояния MD5 и сохранения отдельной проверки START_PRINT."""
from harness import MatrixCase


class Md5Test(MatrixCase):
    SCENARIOS = (("unchecked", {"check_md5": 0}),
                 ("checked", {"check_md5": 1}))

    def runTest(self):
        m = self.macros()
        self.assertEqual(m.render("_CHECK_START_PRINT", FILENAME="test.gcode"),
                         ['RUN_SHELL_COMMAND CMD=check_start_print PARAMS="test.gcode"'])
        # Проверка файлов, отмены и сохранения результата выполняется
        # настоящим Python CHECK_MD5 в Md5FileTest.
