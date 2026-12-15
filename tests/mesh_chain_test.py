"""Выполнение цепочки MESH_TEST и проверка остановки при ошибке."""
from harness import MatrixCase


class MeshChainTest(MatrixCase):
    SCENARIOS = (
        ("disabled", {"mesh_test": 0}),
        ("normal", {"mesh_test": 1}),
        ("reject", {"mesh_test": 1}),
        ("fallback", {"mesh_test": 2}),
    )

    def runTest(self):
        m = self.macros()
        mode = m.variables["mesh_test"]
        m.host.set_variable("_START_PRINT", "zbed_temp", "60.0")
        m.host.set_variable("_START_PRINT", "zextruder_temp", "210.0")
        m.host.set_variable("_TEST_POINT", "temp_z_offset", "0.2")
        m.host.set_variable("_KAMP_Settings", "fuzz_amount", "0.0")
        m.printer["toolhead"]["homed_axes"] = "xyz"
        x, y = m.printer["bed_mesh"]["mesh_min"]
        m.printer["gcode_move"]["gcode_position"].update(x=x + 20, y=y + 20)
        m.set_probe(0.8 if self.scenario in ("reject", "fallback") else 0.0)
        external = {"G1", "G90", "G92", "M400", "RESPOND",
                    "SAVE_GCODE_STATE", "_SAVE_GCODE_STATE", "RESTORE_GCODE_STATE"}
        # Результат PROBE задан стендом; полноценная механика и KAMP здесь
        # не исполняются. KAMP проверяется своей группой.
        boundaries = {"PROBE", "LOAD_CELL_TARE", "KAMP"}
        if self.scenario == "reject":
            reason = ("WARNING: Последний probe ВЫШЕ карты стола на 0.700 мм! "
                      "Используйте SAVE_ZMOD_DATA MESH_TEST=2 для автоматического запуска KAMP при ошибке"
                      if self.lang == "ru" else
                      "WARNING: Last probe ABOVE mesh maximum by 0.700 mm! "
                      "Use SAVE_ZMOD_DATA MESH_TEST=2 to automatically launch KAMP if an error occurs")
            with self.expect_command_error(m.error, reason, "_MESH_COMPARE"):
                m.host.execute("_MESH_TEST\n"
                               "SET_GCODE_VARIABLE MACRO=_TEST_POINT "
                               "VARIABLE=temp_z_offset VALUE=9",
                               external=external, boundaries=boundaries)
            self.assertEqual(m.host.trace[-1][1], "_MESH_COMPARE")
        else:
            m.host.execute("_MESH_TEST", external=external, boundaries=boundaries)
        trace = m.host.trace
        calls = [name for kind, name, line in trace if kind == "macro"]
        self.assertEqual(calls[0], "_MESH_TEST")
        self.assertEqual("_MESH_PROBE" in calls, mode != 0)
        self.assertEqual("_MESH_COMPARE" in calls, mode != 0)
        if mode:
            self.assertLess(calls.index("_MESH_PROBE"), calls.index("_MESH_COMPARE"))
            self.assertIn("_G28", calls)
            self.assertIn("_TEST_MIN_MAX", calls)
        self.assertEqual(any(kind == "boundary" and name == "KAMP"
                             for kind, name, line in trace), self.scenario == "fallback")
        self.assertEqual(m.printer["gcode_macro _TEST_POINT"]["temp_z_offset"], 0.0)
