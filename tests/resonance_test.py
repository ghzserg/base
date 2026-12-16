"""Шейперы, ремни, винты стола и подготовка сопла."""
from harness import MatrixCase


class ResonanceTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        client = m.printer["gcode_macro _CLIENT_VARIABLE"]
        for x, y in ((1, 0), (0, 1), (1, 1)):
            commands = m.render("ZSHAPER", X=x, Y=y)
            self.assertEqual(commands[:4], ["_G28", "G90", "_GOTO_MID", "_GOTO_SHAPER"])
            self.assertEqual(commands[-1], "_GOTO_END_SHAPER")
            for axis, enabled in (("X", x), ("Y", y)):
                measure = f"TEST_RESONANCES AXIS={axis} NAME={axis}"
                graph = f'RUN_SHELL_COMMAND CMD=zshaper_new PARAMS="{axis}"'
                self.assertEqual(measure in commands, bool(enabled))
                self.assertEqual(graph in commands, bool(enabled))
                if enabled:
                    self.assertLess(commands.index(measure), commands.index(graph))
        for spectrogram in (0, 1):
            commands = m.render("BELTS_SHAPER_CALIBRATION", SPECTROGRAM=spectrogram)
            self.assertTrue(commands[-1].startswith(
                f"_GUPPY_BELTS_SHAPER_CALIBRATION SPECTROGRAM={spectrogram if client['ad5m'] else 0} "))
            belts = m.render("_GUPPY_BELTS_SHAPER_CALIBRATION", SPECTROGRAM=spectrogram,
                             FREQ_START=10, FREQ_END=80, HZ_PER_SEC=2)
            self.assertIn("TEST_RESONANCES AXIS=1,1 OUTPUT=raw_data NAME=b FREQ_START=10.0 FREQ_END=80.0 HZ_PER_SEC=2.0", belts)
            self.assertIn("TEST_RESONANCES AXIS=1,-1 OUTPUT=raw_data NAME=a FREQ_START=10.0 FREQ_END=80.0 HZ_PER_SEC=2.0", belts)
            graph = next(c for c in belts if c.startswith("RUN_SHELL_COMMAND CMD=guppy_belts_calibration "))
            self.assertEqual(" -n " in graph, spectrogram == 0)
            for axis, suffix in (("1.000,-1.000", "a"), ("1.000,1.000", "b")):
                if self.new:
                    axis += ",0.000"
                self.assertIn(f"/tmp/raw_data_axis={axis}_{suffix}.csv", graph)
            self.assertIn(f"--{self.lang}", graph)
        for axis, raw in (("X", "x"), ("y", "y"), ("a", "1,-1"), ("b", "1,1")):
            commands = m.render("_GUPPY_EXCITATE_AXIS_AT_FREQ", AXIS=axis, FREQUENCY=30, TIME=3)
            self.assertEqual(commands, ["_GOTO_SHAPER",
                f"TEST_RESONANCES OUTPUT=raw_data AXIS={raw} FREQ_START=29 FREQ_END=31 HZ_PER_SEC=1.0",
                "M400", "_GOTO_END_SHAPER"])
        with self.expect_command_error(m.error,
                "AXIS selection invalid. Should be either x, y, a or b!",
                "_GUPPY_EXCITATE_AXIS_AT_FREQ"):
            m.render("_GUPPY_EXCITATE_AXIS_AT_FREQ", AXIS="z")
        for save in (0, 1):
            commands = m.render("AUTO_FULL_BED_LEVEL", BED_TEMP=60, EXTRUDER_TEMP=210, SAVE=save)
            self.assertEqual(commands[:2], ["_G28",
                "_FULL_BED_LEVEL EXTRUDER_TEMP=210.0 BED_TEMP=60.0 PROFILE=auto"])
            self.assertEqual(commands[2:], ["_STOP", "_SAVE_CONFIG"] if save else ["_STOP"])
        screws = m.render("BED_LEVEL_SCREWS_TUNE", BED_TEMP=60)
        self.assertLess(screws.index("_HOME"), screws.index("LOAD_CELL_TARE"))
        self.assertEqual(screws[-1], "SCREWS_TILT_CALCULATE")
        commands = m.render("SCREWS_TILT_CALCULATE")
        self.assertEqual("_T_OUT NO_Z=0" in commands, bool(client["c5pro"]))
        self.assertIn("_SCREWS_TILT_CALCULATE", commands)
        self.assertEqual(commands[-1], "G1 X0 Y0 F3000" if client["ad5m"] else "G1 X110 Y110 F3000")
        self.assertEqual(m.render("CLEAR_NOZZLE", EXTRUDER_TEMP=215, BED_TEMP=60, IGNORE_TEMP=1, PRECLEAR=1),
                         ["_ORIG_CLEAR_NOZZLE EXTRUDER_TEMP=215.0 BED_TEMP=60.0 IGNORE_TEMP=1 PRECLEAR=1",
                          "ZCONTROL_OFF"])
        for weight in (1500, 1000):
            self.assertEqual(m.render("NOZZLE_CONTROL", WEIGHT=weight),
                             [f'RUN_SHELL_COMMAND CMD=znozzle PARAMS="{weight}"'])

        self.assertEqual(m.render("_GOTO_MESH"), ["_GOTO_MID"])
        # Обёртка SET_PIN на новом Klipper AD5M сохраняет специальную команду H1.
        if client["ad5m"] and self.new and m.config.has_section("gcode_macro SET_PIN"):
            self.assertEqual(m.render("SET_PIN", PIN="level_h1", VALUE=1), ["H1"])
            for pin, value in (("level_h1", 0), ("test_pin", 1)):
                commands = m.render("SET_PIN", PIN=pin, VALUE=value)
                self.assertEqual(len(commands), 1)
                self.assertEqual(commands[0].split()[0], "_SET_PIN")
                self.assertEqual(set(commands[0].split()[1:]),
                                 {f"PIN={pin}", f"VALUE={value}"})

        # Подготовка измерения на C5 требует установленной головы.
        self.assertEqual(m.render("_GOTO_MID"), [])
        self.assertEqual(m.render("_GOTO_SHAPER"),
                         ["_T_IN T=1", "G1 X130 Y130 F6000", "M400"]
                         if client["c5pro"] else [])
        self.assertEqual(m.render("_GOTO_END_SHAPER"),
                         ["_T_OUT NO_Z=0"] if client["c5pro"] else [])
