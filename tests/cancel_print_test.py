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
        self.check_cooldown(m)

    def check_cooldown(self, m):
        p = m.printer
        p["pause_resume"]["is_paused"] = False
        p["heater_bed"] = {"target": 0, "temperature": 60}
        p["extruder"] = {"target": 0, "temperature": 200}
        p["fan_generic fanM106"] = {"speed": 0}
        p["fan_generic chamber_fan"] = {"speed": 0}
        part = "_SET_FAN_SPEED FAN=fanM106 SPEED="
        aux = "_SET_FAN_SPEED FAN=chamber_fan SPEED="
        poll = "UPDATE_DELAYED_GCODE ID=_CHECK_COOLDOWN DURATION=5"
        timer = "UPDATE_DELAYED_GCODE ID=_COOLDOWN_TIMEOUT DURATION="

        def tick(state, command="_COOLDOWN"):
            p["print_stats"]["state"] = state
            trace = m.host.execute(command, external={"_SET_FAN_SPEED", "UPDATE_DELAYED_GCODE"})
            return [line for kind, _, line in trace if kind == "external"]

        self.assertEqual(tick("printing"), [])
        self.assertEqual(tick("complete"), [])
        save = m.render("SAVE_ZMOD_DATA", COOL_BED=2, COOL_NOZZLE=1)
        m.variables.update(cool_bed=2, cool_nozzle=1)
        if p["gcode_macro _CLIENT_VARIABLE"]["c5pro"]:
            self.assertNotIn("_COOLDOWN", save)
            self.assertEqual(tick("printing"), [])
            self.assertEqual(tick("complete"), [])
            return
        self.assertIn("SAVE_VARIABLE VARIABLE=cool_bed VALUE=2", save)
        self.assertIn("SAVE_VARIABLE VARIABLE=cool_nozzle VALUE=1", save)
        self.assertIn("_COOLDOWN", save)
        for state in ("complete", "printing", "paused", "cancelled", "printing", "error"):
            self.assertEqual(tick(state), [poll])

        self.assertEqual(tick("printing"), [poll])
        self.assertEqual(tick("complete"), [part + "1", aux + "1", timer + "1800", poll])
        p["extruder"]["temperature"] = 50
        self.assertEqual(tick("standby"), [part + "0", poll])
        p["heater_bed"]["temperature"] = 40
        self.assertEqual(tick("standby"), [aux + "0", timer + "0", poll])

        # Явная команда до первой проверки не мешает обдуву второй зоны.
        p["heater_bed"]["temperature"] = 60
        p["extruder"]["temperature"] = 200
        tick("printing")
        p["print_stats"]["state"] = "complete"
        manual = m.render("SET_FAN_SPEED", FAN="fanM106", SPEED=0)
        self.assertEqual(tick("complete", "\n".join(manual)), [part + "0"])
        self.assertEqual(tick("complete"), [aux + "1", timer + "1800", poll])
        self.assertEqual(tick("printing"), [aux + "0", timer + "0", poll])

        # Общий вентилятор остаётся включённым, пока не остынут оба узла.
        m.variables["cool_bed"] = 1
        self.assertEqual(tick("complete"), [part + "1", timer + "1800", poll])
        p["heater_bed"]["temperature"] = 40
        self.assertEqual(tick("complete"), [poll])
        self.assertIn("_COOLDOWN STOP=1", m.render("_PREPARE_PRINT"))
        p["extruder"]["temperature"] = 50
        self.assertEqual(tick("complete"), [part + "0", timer + "0", poll])

        m.variables["cool_bed"] = 0
        p["extruder"]["temperature"] = 200
        for reason in ("timeout", "reheat", "printing", "manual", "disable"):
            tick("printing")
            self.assertEqual(tick("complete"), [part + "1", timer + "1800", poll])
            command = "_COOLDOWN"
            if reason == "timeout":
                command = "_COOLDOWN STOP=1"
            elif reason == "reheat":
                p["heater_bed"]["target"] = 60
            elif reason == "manual":
                manual = m.render("SET_FAN_SPEED", FAN="fanM106", SPEED=1)
                self.assertEqual(tick("complete", "\n".join(manual)), [part + "1", timer + "0"])
                self.assertEqual(tick("complete"), [poll])
                continue
            elif reason == "disable":
                m.variables["cool_nozzle"] = 0
            state = "printing" if reason == "printing" else "complete"
            expected = [part + "0", timer + "0"]
            self.assertEqual(tick(state, command), expected if reason == "disable" else expected + [poll])
            p["heater_bed"]["target"] = 0

        m.variables["cool_bed"] = 2
        p["heater_bed"]["temperature"] = 60
        for speed in (0.5, None):
            if speed is None:
                del p["fan_generic chamber_fan"]
            else:
                p["fan_generic chamber_fan"]["speed"] = speed
            tick("printing")
            self.assertEqual(tick("complete"), [poll])
