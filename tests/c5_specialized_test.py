"""Контракты калибровки и датчиков C5/C5 Pro."""
from harness import MatrixCase


class C5SpecializedTest(MatrixCase):
    SCENARIOS = (("calibration", {}), ("sensors", {}), ("wiper", {}), ("colors", {}), ("purge_lines", {}), ("heater", {}))

    def runTest(self):
        if self.profile.repo != "z_c5pro" or (self.screen and self.scenario not in ("wiper", "colors", "purge_lines")):
            self.skipTest("Управление головами C5 без родного экрана")
        m = self.macros()
        if self.scenario == "heater":
            # Проверяем только конфигурации с физическим нагревателем камеры.
            if not m.config.has_section("heater_generic chamber_heater"):
                self.skipTest("Нет нагревателя камеры")
            self.assertEqual(m.render("M191", S=40), ["_T_HEATER TEMP=40.0 WAIT=1"])
            self.assertEqual(m.render("_T_HEATER", TEMP=40), [
                "SET_FAN_SPEED FAN=chamber_heat_fan SPEED=0.900",
                "SET_FAN_SPEED FAN=chamber_loop_fan SPEED=0.300",
                "SET_HEATER_TEMPERATURE HEATER=chamber_heater TARGET=40.0"])
            self.assertEqual(m.render("_T_HEATER", TEMP=0, WAIT=1), [
                "SET_HEATER_TEMPERATURE HEATER=chamber_heater TARGET=0",
                "SET_FAN_SPEED FAN=chamber_heat_fan SPEED=0.000",
                "SET_FAN_SPEED FAN=chamber_loop_fan SPEED=0.000"])
            self.assertEqual(m.render("_T_HEATER", TEMP=40, WAIT=1)[-1],
                             'TEMPERATURE_WAIT SENSOR="heater_generic chamber_heater" MINIMUM=37.0')
            return
        if self.scenario == "purge_lines":
            self.check_purge_lines(m)
            return
        if self.scenario == "colors":
            self.assertEqual(m.render("COLOR"), ["GET_ZCOLOR"])
            self.assertEqual(m.render("RESET_ZCOLOR"), [
                "RESPOND TYPE=command MSG=action:prompt_end",
                "CHANGE_ZCOLOR SLOT=1 HEX=FEF043 TYPE=PLA",
                "CHANGE_ZCOLOR SLOT=2 HEX=FFFFFF TYPE=PLA",
                "CHANGE_ZCOLOR SLOT=3 HEX=161616 TYPE=PLA",
                "CHANGE_ZCOLOR SLOT=4 HEX=F72224 TYPE=PLA"])
            self.assertEqual(m.render("_T_OUT_ZCOLOR"), [
                "RESPOND TYPE=command MSG=action:prompt_end",
                "_G28", "_T_OUT HEATER_OFF=1 NO_Z=0", "COLOR"])
            return
        if self.scenario == "wiper":
            self.assertEqual(m.render("_WIPER"), [
                "G1 Y13.8 F2400", "G1 X266.5 F6000", "M400",
                "G1 Z1.0 F600", "M400"])
            self.assertEqual(m.render("_WIPER", X=250, Y=15, Z=2), [
                "G1 Y15.0 F2400", "G1 X250.0 F6000", "M400",
                "G1 Z2.0 F600", "M400"])
            self.assertEqual(m.render("_WIPER", START=0), [])
            self.assertEqual(m.render("T_INFO"), ["_T_INFO"])
            return
        if self.scenario == "calibration":
            for t in range(4):
                self.assertEqual(m.render("_T_USE", T=t),
                                 [f"_T_IN_ZCOLOR SLOT={t+1} NAPR=0 NOCOLOR=1"])
                self.assertEqual(m.render("CALIBRATE_DOCK", T=t),
                                 [f"_T_CALIBRATE_DOCK T={t}"])
            self.assertEqual(m.render("M141", S=45), ["_T_HEATER TEMP=45.0"])
            self.assertEqual(m.render("M141", S=0), ["_T_HEATER TEMP=0.0"])
            commands = m.render("CALIBRATE_EXTRUDERS", T0=1, T1=0, T2=1, T3=0)
            self.assertIn('RESPOND TYPE=command MSG="action:prompt_text T0=1, T1=0, T2=1, T3=0"', commands)
            self.assertIn('RESPOND TYPE=command MSG="action:prompt_footer_button OK|_T_CALIBRATE_EXTRUDERS T0=1 T1=0 T2=1 T3=0|primary"', commands)
            self.assertEqual(commands[-1], 'RESPOND TYPE=command MSG="action:prompt_show"')
            self.assertFalse(any(c.startswith("_T_CALIBRATE_EXTRUDERS") for c in commands))
            return

        p = m.printer
        for t in range(4):
            with self.subTest(tool=t):
                p["print_stats"].update(state="printing", filament_used=123.5)
                commands = m.render("_SENSOR_RUNOUT_HANDLER", T=t)
                self.assertEqual(commands[:4], [
                    f"SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=start_e{t} VALUE=123.5",
                    "SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=not_pause VALUE=False",
                    "UPDATE_DELAYED_GCODE ID=_WAIT_E_CHECK DURATION=2",
                    f"_SET_FILAMENT_SENSOR SENSOR=fm_ex{t} ENABLE=0"])
                self.assertNotIn("PAUSE", commands)
                self.assertTrue(any("Manual|_SENSOR_NOT_PAUSE" in c for c in commands))
                self.assertEqual(m.render("_SENSOR_NOT_PAUSE"), [
                    "RESPOND TYPE=command MSG=action:prompt_end",
                    "SET_GCODE_VARIABLE MACRO=_WAIT_E_VARS VARIABLE=not_pause VALUE=True"])
                for detected in (True, False):
                    p[f"filament_switch_sensor fd_ex{t}"] = {"filament_detected": detected}
                    for jam in (0, 1):
                        commands = m.render("_PRINT_PAUSE_MOTION", T=t, JAM=jam)
                        if jam and not detected:
                            self.assertEqual(commands, [])
                        else:
                            self.assertEqual(commands[:3], [
                                "M400",
                                f"SET_GCODE_VARIABLE MACRO=_CLIENT_VARIABLE VARIABLE=runout_sensor VALUE='\"filament_switch_sensor fd_ex{t}\"'",
                                "PAUSE"])
                            self.assertTrue(commands[-1].startswith("_NOTIFY "))
                            self.assertIn(f"T{t}", commands[-1])
                for state in ("standby", "printing"):
                    p["print_stats"]["state"] = state
                    for auto in (0, 1):
                        m.variables["autoinsert"] = auto
                        expected = [f"RUN_ZCOLOR SLOT={t+1} HIDE=1"] if auto and state != "printing" else []
                        self.assertEqual(m.render("_SENSOR_INSERT_HANDLER", T=t), expected)
                    if state != "printing":
                        self.assertEqual(m.render("_SENSOR_RUNOUT_HANDLER", T=t), [])
        commands = m.render("_SHOW_DOOR_PROMPT", MSG="Door open")
        self.assertEqual(commands, [
            'RESPOND TYPE=command MSG="action:prompt_begin Info"',
            'RESPOND TYPE=command MSG="action:prompt_text Door open"',
            'RESPOND TYPE=command MSG="action:prompt_footer_button Ok|RESPOND TYPE=command MSG=action:prompt_end|primary"',
            'RESPOND TYPE=command MSG="action:prompt_show"'])

    def check_purge_lines(self, m):
        expected = {
            "_CLEAR1": ["G90", "M83", "G1 E-0.2 F800", "G1 Z3 F6000",
                        "G1 X50 Y256 Z0.25 F4800", "M400", "G1 X70 E3 F900",
                        "G1 X200 E10 F1800", "G0 Y255.6", "G1 X130 E5 F1800", "G92 E0"],
            "_CLEAR2": ["G90", "M83", "G1 E-0.2 F800", "G1 Z3 F6000",
                        "G1 X256 Y0 Z0.2 F6000", "M400", "G1 Z0.2 F1200",
                        "G1 E2 F800", "G1 X130 E9 F1000", "G1 X50 E12.5 F1000",
                        "G1 E-0.2 F800", "G92 E0"],
            "_CLEAR3": ["G90", "M83", "G1 Z3 F6000", "G1 E-0.2 F800", "G1 X190 Y0 Z0.2 F4800",
                        "M400", "G1 X130 E9 F1000", "G1 X50 E12.5 F1000", "G92 E0"],
            "_CLEAR4": ["G90", "M83", "G1 Z3 F6000", "G1 E-1.5 F800",
                        "G1 X256 Y151 F6000", "M400", "G1 E2 F800",
                        "G1 Y151 Z0.2 F4800", "G1 Y71 E9 F1000",
                        "G1 Y11 E12.5 F1000", "G92 E0"],
        }
        for name, commands in expected.items():
            with self.subTest(macro=name):
                self.assertEqual(m.render(name)[1:], commands)
        for pause in (0, 2):
            commands = [c.split("#")[0].strip() for c in m.render("_CLEAR_TRAP", NEED_PAUSE=pause)]
            self.assertEqual(commands, [
                f"G4 P{pause * 1000}", "G0 X250 Y250 F16000", "G0 X269 Y254 F8000",
                "_SAVE_MOTION_LIMITS", "SET_VELOCITY_LIMIT SQUARE_CORNER_VELOCITY=5",
                "SET_VELOCITY_LIMIT ACCEL=3000"] +
                ["G2 J1 F3000", "G3 J-2 F3000", "G3 I-3 F6000", "G2 I3 F6000"] * 3 +
                ["_RESTORE_MOTION_LIMITS", "G1 X254 Y254"])
