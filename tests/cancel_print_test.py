"""Отмена и завершение печати."""
from harness import MatrixCase


class CancelPrintTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        screen = self.screen
        for state in ("printing", "paused"):
            p["print_stats"]["state"] = state
            p["pause_resume"]["is_paused"] = state == "paused"
            cancel = m.render("CANCEL_PRINT")
            self.assertIn("_BEFORE_CANCEL_PRINT", cancel)
            self.assertIn("_ZMOD_CANCEL_PREPARED", cancel)
            if screen:
                self.assertIn('RUN_SHELL_COMMAND CMD=zsend PARAMS="M26"', cancel)
                self.assertLess(cancel.index("_STOP"), cancel.index("CANCEL_PRINT_BASE"))
            else:
                self.assertLess(cancel.index("TURN_OFF_HEATERS"),
                                cancel.index("CANCEL_PRINT_BASE"))
        if screen:
            p["gcode_macro _CANCEL_PRINT"]["cancel_send"] = 1
            self.assertNotIn('RUN_SHELL_COMMAND CMD=zsend PARAMS="M26"',
                             m.render("CANCEL_PRINT"))
        stop = m.render("_STOP")
        for command in ("M140 S0", "M104 S0 T0", "TURN_OFF_HEATERS",
                        "_RESET_FAST_KAMP FROM=_STOP", "_RESET_SPEED"):
            self.assertIn(command, stop)
        if client["c5pro"]:
            for index in range(1, 4):
                self.assertIn(f"M104 S0 T{index}", stop)
        end = m.render("END_PRINT")
        self.assertIn("_STOP" if screen else "_COMMON_END_PRINT", end)
        self.assertIn("_USER_END_PRINT", end)
