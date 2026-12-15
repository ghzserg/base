"""Загрузка и компиляция макросов."""
from harness import MatrixCase


class MacrosTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        cfg, p = m.config, m.printer
        profile, screen = self.profile, self.screen
        client = p["gcode_macro _CLIENT_VARIABLE"]
        self.assertEqual(client["ad5m"], profile.repo == "z_ff5m")
        self.assertEqual(client["ad5x"], profile.repo == "z_ad5x")
        self.assertEqual(client["c5pro"], profile.repo == "z_c5pro")
        self.assertEqual(p["gcode_macro _SCREEN"]["screen"], screen)
        self.assertEqual(p["gcode_macro START_PRINT"]["screen"], screen)
        for name in ("_KAMP_Settings", "_KAMP_BED_MESH_CALIBRATE",
                     "LINE_PURGE", "_SMART_PARK", "SAVE_ZMOD_DATA", "GET_ZMOD_DATA"):
            self.assertIn("gcode_macro " + name, cfg)
