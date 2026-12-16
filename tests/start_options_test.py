"""Варианты глобальных параметров начала печати."""
from harness import MatrixCase


class StartOptionsTest(MatrixCase):
    SCENARIOS = (
        ("default", {}),
        ("full_mesh", {"print_leveling": 1, "use_kamp": 0}),
        ("adaptive_mesh", {"print_leveling": 1, "use_kamp": 1}),
        ("priming_off", {"disable_priming": 1}),
        ("priming_on", {"disable_priming": 0, "clear": "LINE_PURGE"}),
        ("skew_on", {"disable_skew": 0}),
        ("skew_off", {"disable_skew": 1}),
        ("mesh_off", {"mesh_test": 0}),
        ("mesh_on", {"mesh_test": 1}),
        ("zoffset_off", {"load_zoffset": 0}),
        ("zoffset_on", {"load_zoffset": 1}),
        ("md5_off", {"force_md5": 0, "check_md5": 0}),
        ("md5_on", {"force_md5": 1, "check_md5": 0}),
        ("md5_checked", {"force_md5": 1, "check_md5": 1}),
    )

    def runTest(self):
        m = self.macros()
        m.host.set_variable("_START_PRINT", "zbed_temp", "60.0")
        m.host.set_variable("_START_PRINT", "zextruder_temp", "210.0")
        m.printer["virtual_sdcard"]["file_path"] = "regression.gcode"
        commands = m.render("_START_PRINT")
        leveling = m.variables.get("print_leveling", 0) == 1
        kamp = m.variables.get("use_kamp", 0) == 1
        self.assertEqual("_START_MESH" in commands, not leveling)
        self.assertEqual("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0" in commands,
                         leveling and kamp and not self.screen)
        self.assertEqual("_FULL_BED_LEVEL BED_TEMP=60.0 EXTRUDER_TEMP=210.0" in commands,
                         leveling and not kamp and not self.screen)
        self.assertEqual("LINE_PURGE" in commands,
                         m.variables.get("disable_priming", 0) == 0)
        self.assertEqual("SKEW_PROFILE LOAD=skew_profile" in commands,
                         m.variables.get("disable_skew", 1) == 0)
        self.assertEqual("_MESH_TEST" in commands,
                         not leveling and m.variables.get("mesh_test", 1) != 0)
        self.assertEqual("LOAD_GCODE_OFFSET" in commands,
                         self.profile.repo != "z_c5pro" and not self.screen
                         and m.variables.get("load_zoffset", 1) == 1)
        self.assertEqual("CHECK_MD5 DELETE=True" in commands,
                         m.variables.get("force_md5", 1) == 1
                         and m.variables.get("check_md5", 0) == 0)
