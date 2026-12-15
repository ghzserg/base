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
