"""Подготовка карты стола, выбор KAMP и PID-калибровка."""
from harness import MatrixCase


class MeshCalibrationTest(MatrixCase):
    SCENARIOS = (("full", {"use_kamp": 0}), ("kamp", {"use_kamp": 1}),
                 ("legacy_purge", {"zclear": "_CLEAR2"}),
                 ("invalid_purge", {"clear": "missing_macro"}))

    def runTest(self):
        m = self.macros()
        c5 = m.printer["gcode_macro _CLIENT_VARIABLE"]["c5pro"]
        self.assertEqual(m.render("BED_MESH_CLEAR", FROM="TEST")[-1], "_ORIG_BED_MESH_CLEAR")
        for key in ("LOAD", "SAVE", "REMOVE"):
            commands = m.render("BED_MESH_PROFILE", **{key: "test", "FROM": "TEST"})
            self.assertEqual(commands[-1].split(), ["_ORIG_BED_MESH_PROFILE", key + "=test"])
        commands = m.render("BED_MESH_CALIBRATE", PROFILE="test")
        self.assertEqual(commands[:2], [
            "SET_GCODE_VARIABLE MACRO=_TEST_POINT VARIABLE=temp_z_offset VALUE=0.0",
            "BED_MESH_CLEAR FROM=BED_MESH_CALIBRATE"])
        kamp = m.variables.get("use_kamp", 0) == 1
        self.assertEqual("_KAMP_BED_MESH_CALIBRATE" in commands, kamp)
        self.assertEqual("_BED_MESH_CALIBRATE PROFILE=test" in commands, not kamp)
        self.assertEqual("_T_RESTORE" in commands, bool(c5))
        if c5:
            self.assertLess(commands.index("_T_OUT SAVE_T=1 SAVE_T_TEMP=1 NO_Z=0"),
                            commands.index("_T_RESTORE"))
        fixed = m.render("_FIX_BED_MESH_CALIBRATE", PROFILE="test")
        self.assertLess(fixed.index("_G28"), fixed.index("LOAD_CELL_TARE"))
        self.assertLess(fixed.index("LOAD_CELL_TARE"), fixed.index('_BED_MESH_CALIBRATE PROFILE="test"'))
        self.assertEqual(fixed[-1], "_GOTO_MESH")
        full = m.render("_FULL_BED_LEVEL", BED_TEMP=60, EXTRUDER_TEMP=210, PROFILE="test")
        self.assertEqual(full[-1], "_UGOL_PARK")
        calibration = full.index('_BED_MESH_CALIBRATE PROFILE="test"')
        if c5:
            wait = next(c for c in full if c.startswith("TEMPERATURE_WAIT SENSOR=heater_bed"))
            self.assertEqual(wait.split(), ["TEMPERATURE_WAIT", "SENSOR=heater_bed", "MINIMUM=58.0", "MAXIMUM=63.0"])
            self.assertLess(full.index(wait), calibration)
            self.assertLess(calibration, full.index("_T_RESTORE"))
        else:
            self.assertLess(full.index("_ORIG_CLEAR_NOZZLE EXTRUDER_TEMP=210.0 BED_TEMP=60.0"), calibration)
        adaptive = m.render("KAMP", BED_TEMP=60, EXTRUDER_TEMP=210)
        self.assertLess(adaptive.index("_ORIG_CLEAR_NOZZLE EXTRUDER_TEMP=210.0 BED_TEMP=60.0"),
                        adaptive.index("_KAMP_BED_MESH_CALIBRATE"))
        if c5:
            self.assertLess(adaptive.index("_T_OUT SAVE_T=1 SAVE_T_TEMP=1 NO_Z=0"),
                            adaptive.index("_KAMP_BED_MESH_CALIBRATE"))
            self.assertLess(adaptive.index("_KAMP_BED_MESH_CALIBRATE"), adaptive.index("_T_RESTORE"))
        else:
            self.assertLess(adaptive.index("_KAMP_BED_MESH_CALIBRATE"),
                            adaptive.index("_WAIT_TEMP EXTRUDER_TEMP=210.0 BED_TEMP=60.0 FROM=KAMP"))
        fixed_clear = m.render("_FIX_CLEAR")
        if "zclear" in self.save_variables:
            self.assertEqual(fixed_clear, ['SAVE_VARIABLE VARIABLE=clear VALUE="\\"_CLEAR2\\""',
                                           'SAVE_VARIABLE VARIABLE=zclear VALUE="\\"DISABLED\\""'])
        elif self.save_variables.get("clear") == "missing_macro":
            self.assertEqual(fixed_clear, ['SAVE_VARIABLE VARIABLE=clear VALUE="\\"LINE_PURGE\\""'])
        else:
            self.assertEqual(fixed_clear, [])
        bed = m.render("PID_TUNE_BED", TEMPERATURE=70)
        self.assertLess(bed.index("TURN_OFF_HEATERS"), bed.index("PID_CALIBRATE HEATER=heater_bed TARGET=70"))
        self.assertEqual(bed[-1], "_SAVE_CONFIG")
        for t in ((0, 3) if c5 else (0,)):
            extruder = m.render("PID_TUNE_EXTRUDER", TEMPERATURE=230, COOLER=0, T=t)
            heater = "extruder" if t == 0 else f"extruder{t}"
            self.assertIn("M106 P0 S0.0", extruder)
            self.assertLess(extruder.index(f"M104 S230 T{t}"),
                            extruder.index(f"PID_CALIBRATE HEATER={heater} TARGET=230"))
            self.assertEqual(extruder[-1], "_SAVE_CONFIG")
