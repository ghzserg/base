"""Вход в печать, SD-карта, слой паузы и сохранение состояния."""
from harness import MatrixCase


class PrintEntryTest(MatrixCase):
    SCENARIOS = (
        ("default", {}),
        ("md5", {"force_md5": 1}),
        ("leveling", {"print_leveling": 1, "preclear": 1}),
        ("purge", {"use_kamp": 0, "clear": "_CLEAR2"}),
        ("kamp", {"use_kamp": 1, "clear": "_CLEAR2"}),
        ("notify", {"notify_percent": 5}),
    )

    def runTest(self):
        m = self.macros()
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        p["configfile"]["settings"]["virtual_sdcard"] = {"path": "/test/"}
        m.host.set_variable("_KAMP_Settings", "fast", "False")
        md5 = m.variables.get("force_md5", 0) == 1
        for filename in ("test.gcode", "test.3mf"):
            multifile = filename.endswith(".3mf")
            for macro in ("_PRINT_FILE", "_ZSDCARD_PRINT_FILE") if self.screen else ("_ZSDCARD_PRINT_FILE",):
                commands = m.render(macro, FILENAME=filename, PLATE=2)
                self.assertEqual(commands[0], "_ZMOD_CHECK_PRINT_PREPARED")
                self.assertIn("EXCLUDE_OBJECT_DEFINE RESET=1", commands)
                self.assertEqual(f'CHECK_MD5 DELETE=True FILENAME="/test/{filename}"' in commands,
                                 md5 and not multifile)
                prepared = [c for c in commands if c.startswith("_ZMOD_PRINT_PREPARED ")]
                self.assertEqual(len(prepared), 1)
                self.assertEqual(commands[-1], prepared[0])
                if client["ad5m"] and macro == "_ZSDCARD_PRINT_FILE":
                    self.assertEqual(prepared[0],
                        f'_ZMOD_PRINT_PREPARED COMMAND=SDCARD_PRINT_FILE_MF FILENAME="{filename}" PLATE=2')
                elif not client["ad5m"]:
                    self.assertIn(f'COMMAND=SET_ZCOLOR FILENAME="{filename}"', prepared[0])
                    self.assertIn("PLATE=2", prepared[0])
                elif m.variables.get("print_leveling", 0):
                    self.assertIn(f'CMD=zprint PARAMS="PRINT {filename}"', prepared[0])
                else:
                    self.assertIn(f'CMD=zsend PARAMS="M23 {filename}"', prepared[0])
        reason = "Ошибка! Имя файла не указано." if self.lang == "ru" else "Error! Filename not specified."
        with self.expect_command_error(m.error, reason, "_ZSDCARD_PRINT_FILE"):
            m.render("_ZSDCARD_PRINT_FILE")
        sd = m.render("SDCARD_PRINT_FILE", FILENAME="test.gcode")
        self.assertEqual('_CHECK_START_PRINT FILENAME="/test/test.gcode"' in sd, not self.screen)
        self.assertEqual(sd[-1], "BASE_SDCARD_PRINT_FILE FILENAME=test.gcode")
        scan = m.variables.get("use_kamp", 0) == 1 or m.variables.get("clear", "LINE_PURGE") == "LINE_PURGE"
        self.assertEqual('ZEXCLUDE FAST=1 SCAN_FIRST=1 FILENAME="test.gcode"' in sd, scan)
        m.host.set_variable("_KAMP_Settings", "fast", "True")
        self.assertFalse(any(c.startswith("ZEXCLUDE") for c in m.render("SDCARD_PRINT_FILE", FILENAME="test.gcode")))
        self.assertEqual(m.render("SDCARD_RESET_FILE"), ["ZCONTROL_OFF", "BASE_SDCARD_RESET_FILE"])
        stats = m.render("SET_PRINT_STATS_INFO", CURRENT_LAYER=3)
        self.assertEqual("_NOTIFY_ON_PERCENT" in stats, m.variables.get("notify_percent", 0) > 0)
        self.assertEqual(stats[-1], "SET_PRINT_STATS_INFO_BASE CURRENT_LAYER=3")
        m.host.set_variable("SET_PRINT_STATS_INFO", "pause_next_layer", "{'enable': True, 'call': 'PAUSE'}")
        stats = m.render("SET_PRINT_STATS_INFO", CURRENT_LAYER=3)
        self.assertTrue(any(c.startswith("PAUSE") for c in stats))
        self.assertIn("SET_PAUSE_NEXT_LAYER ENABLE=0", stats)
        m.host.set_variable("SET_PRINT_STATS_INFO", "pause_next_layer", "{'enable': False, 'call': 'PAUSE'}")
        m.host.set_variable("SET_PRINT_STATS_INFO", "pause_at_layer", "{'enable': True, 'layer': 4, 'call': 'PAUSE'}")
        self.assertNotIn("SET_PAUSE_AT_LAYER ENABLE=0", m.render("SET_PRINT_STATS_INFO", CURRENT_LAYER=3))
        self.assertIn("SET_PAUSE_AT_LAYER ENABLE=0", m.render("SET_PRINT_STATS_INFO", CURRENT_LAYER=4))
        if self.screen:
            self.assertEqual(m.render("M25"), ["ZCONTROL_OFF", "M25.1", "UPDATE_DELAYED_GCODE ID=_GOTO_PAUSE DURATION=10"])
            p["virtual_sdcard"]["file_path"] = "test.gcode"
            m.host.set_variable("_KAMP_Settings", "fast", "False")
            commands = m.render("M26", S=0)
            self.assertEqual('ZEXCLUDE FAST=1 SCAN_FIRST=1 FILENAME="test.gcode"' in commands, scan)
            self.assertEqual(commands[-1], "M26.1 S=0")
            for enable in (0, 1):
                self.assertEqual(m.render("SET_STEPPER_ENABLE", STEPPER="stepper_x", ENABLE=enable),
                                 ["ZCONTROL_ON" if enable else "ZCONTROL_OFF",
                                  f"_SET_STEPPER_ENABLE STEPPER=stepper_x ENABLE={enable}"])
            p["gcode_move"]["absolute_coordinates"] = False
            p["gcode_move"]["gcode_position"]["z"] = 20.
            self.assertEqual(m.render("SAVE_GCODE_STATE", NAME="PAUSE_state"),
                             ["_SAVE_GCODE_STATE NAME=PAUSE_state", "G90", "G1 Z25.0 F6000", "G91"])
            p["gcode_move"]["gcode_position"]["z"] = 215.
            self.assertEqual(m.render("SAVE_GCODE_STATE", NAME="PAUSE_state"),
                             ["_SAVE_GCODE_STATE NAME=PAUSE_state"])
        else:
            self.assertEqual(m.render("M25"), ["ZCONTROL_OFF", "PAUSE", "M400"])
            for paused in (False, True):
                p["pause_resume"]["is_paused"] = paused
                self.assertEqual(m.render("M24"), ["ZCONTROL_ON", "RESUME" if paused else "M24.1"])
