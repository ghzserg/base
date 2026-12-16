"""Проверка карты стола и коррекции Z-offset."""
from harness import MatrixCase


class MeshTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        # Входные температуры задаём независимо от START_PRINT.
        m.host.set_variable("_START_PRINT", "zbed_temp", "60.0")
        m.host.set_variable("_START_PRINT", "zextruder_temp", "210.0")
        m.host.set_variable("_START_PRINT", "zforce_kamp", "False")
        for mode in range(5):
            m.variables["mesh_test"] = mode
            commands = m.render("_MESH_TEST")
            self.assertEqual("_MESH_PROBE" in commands, mode in (1, 2))
            self.assertEqual("_MESH_COMPARE" in commands, mode in (1, 2))
            self.assertEqual("_FIND_POINT" in commands, mode in (3, 4))
        m.variables["mesh_test"] = 1
        m.set_probe(0.0)
        self.assertFalse(any(c.startswith("KAMP ") for c in m.render("_MESH_COMPARE")))
        for delta in (-0.8, 0.8):
            m.set_probe(delta)
            if self.lang == "ru":
                reason = ("WARNING: Последний probe НИЖЕ минимума карты стола на 0.700 мм!"
                          if delta < 0 else
                          "WARNING: Последний probe ВЫШЕ карты стола на 0.700 мм!")
                reason += " Используйте SAVE_ZMOD_DATA MESH_TEST=2 для автоматического запуска KAMP при ошибке"
            else:
                direction = "BELOW mesh minimum" if delta < 0 else "ABOVE mesh maximum"
                reason = (f"WARNING: Last probe {direction} by 0.700 mm! "
                          "Use SAVE_ZMOD_DATA MESH_TEST=2 to automatically launch KAMP if an error occurs")
            with self.expect_command_error(m.error, reason, "_MESH_COMPARE"):
                m.render("_MESH_COMPARE")
            m.variables["mesh_test"] = 2
            self.assertIn("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0",
                          m.render("_MESH_COMPARE"))
            m.variables["mesh_test"] = 1
        m.set_probe(0.1)
        m.variables["mesh_test"] = 3
        point = m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset)
        adjust = next(c for c in point if c.startswith("_SET_GCODE_OFFSET_FAST Z_ADJUST="))
        self.assertAlmostEqual(float(adjust.split("Z_ADJUST=")[1].split()[0]), 0.1)
        m.set_probe(0.8)
        reason = ("ВНИМАНИЕ: Последний probe ПРЕВЫШАЕТ сохранённое значение на 0.8000 мм! "
                  "Используйте SAVE_ZMOD_DATA MESH_TEST=4 для автоматического запуска KAMP при ошибке"
                  if self.lang == "ru" else
                  "WARNING: Last probe EXCEEDS saved value by 0.8000 mm! "
                  "Use SAVE_ZMOD_DATA MESH_TEST=4 to automatically launch KAMP if an error occurs")
        with self.expect_command_error(m.error, reason, "_TEST_POINT"):
            m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset)
        m.variables["mesh_test"] = 4
        self.assertIn("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0",
                      m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset))

        # Центральная точка карты выбирается по расстоянию, а не по высоте.
        mesh = m.printer["bed_mesh"]
        mesh.update(profile_name="auto", mesh_min=(20., 30.), mesh_max=(60., 70.),
                    probed_matrix=[[0.0, 0.1, 0.2], [0.3, 0.4, 0.5], [0.6, 0.7, 0.8]])
        commands = m.render("_FIND_POINT")
        self.assertIn("SET_GCODE_VARIABLE MACRO=_TEST_POINT VARIABLE=temp_z_offset VALUE=0.0", commands)
        self.assertIn("_ORIG_CLEAR_NOZZLE EXTRUDER_TEMP=210.0 BED_TEMP=60.0", commands)
        self.assertEqual([c for c in commands if c.startswith("_PROBE_POINT ")],
                         ["_PROBE_POINT X=40.0 Y=50.0 Z=0.4"])
        self.assertEqual(commands[-1], "_STOP_FAN")
        mesh["profile_name"] = ""
        self.assertEqual(m.render("_FIND_POINT"),
                         ["SET_GCODE_VARIABLE MACRO=_TEST_POINT VARIABLE=temp_z_offset VALUE=0.0"])
        commands = m.render("_PROBE_POINT", X=40, Y=50, Z=0.4)
        self.assertEqual(commands[:3], ["_G28", "M400", "_TEST_MIN_MAX PROBE=1"])
        self.assertLess(commands.index("SAVE_GCODE_STATE NAME=_probe_point"),
                        commands.index("G1 X40.0 F6000"))
        self.assertLess(commands.index("G1 Y50.0 F6000"), commands.index("LOAD_CELL_TARE"))
        self.assertLess(commands.index("LOAD_CELL_TARE"), commands.index("PROBE"))
        self.assertLess(commands.index("PROBE"), commands.index("G1 Z5 F300"))
        self.assertEqual(commands[-2], "RESTORE_GCODE_STATE MOVE=0 NAME=_probe_point")
        self.assertEqual(commands[-1], f"_TEST_POINT X=40.0 Y=50.0 Z={0.4 + m.probe_offset}")
