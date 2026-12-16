"""Специализированные контракты макросов IFS для AD5X."""
import math

from harness import MatrixCase


class Ad5xSpecializedTest(MatrixCase):
    SCENARIOS = (("purge", {}), ("manual", {}), ("sensors", {}), ("slots", {}), ("clean_board", {}), ("cleaning", {}), ("cutting", {}), ("preclear", {}), ("purge_lines", {}))

    def runTest(self):
        if self.profile.repo != "z_ad5x" or (self.screen and self.scenario not in ("slots", "clean_board", "cleaning", "cutting", "preclear", "purge_lines")):
            self.skipTest("Управление IFS средствами Z-Mod на AD5X без родного экрана")
        m = self.macros()
        p = m.printer
        p["print_stats"].update(state="standby", info={"current_layer": 1})
        p["toolhead"].update(homed_axes="xyz", extruder="extruder")
        p["extruder"] = {"target": 205.0}
        if self.scenario == "clean_board":
            p["probe"] = {"last_z_result": 1.0, "last_probe_position": {"z": 0.75}}
            p["configfile"]["settings"]["probe"] = {"z_offset": 0.25}
            commands = m.render("_CLEAR_BOARD")
            self.assertEqual(commands[:4], [
                'RESPOND PREFIX="info" MSG="Z-probe=1.0"',
                "M106 P0 S255", "G92 E0", "G1 X90 Y-3 F6000"])
            self.assertEqual([c for c in commands if c.startswith("G1 Z")],
                             ["G1 Z1.15 F3000", "G1 Z1.05 F3000"])
            self.assertEqual([c.split()[:2] for c in commands if c.startswith(("G1 X", "G1 Y"))],
                             [["G1", axis] for axis in
                              ("X90", "X130", "Y-5", "X90", "Y-3",
                               "X130", "Y-5", "X90", "Y-3", "X110")])
        elif self.scenario == "purge_lines":
            self.check_purge_lines(m)
        elif self.scenario == "preclear":
            self.check_preclear(m)
        elif self.scenario == "cutting":
            self.check_cutting(m)
        elif self.scenario == "cleaning":
            self.check_cleaning(m)
        elif self.scenario == "slots":
            for slot in range(1, 5):
                self.assertEqual(m.render("SET_EXTRUDER_SLOT", SLOT=slot),
                                 [f"_SET_EXTRUDER_SLOT SLOT={slot}"])
            self.assertEqual(m.render("SET_EXTRUDER_SLOT"), ["_SET_EXTRUDER_SLOT SLOT=0"])
            for channel in range(4):
                self.assertEqual(m.render("CHANGE_FILAMENT", CHANNEL=channel),
                                 [f'RESPOND PREFIX="info" MSG="T{channel}"'])
                if self.screen:
                    self.assertEqual(m.render("_A_CHANGE_FILAMENT", CHANNEL=channel),
                                     [f'RESPOND PREFIX="info" MSG="T{channel}"'])
        elif self.scenario == "purge":
            self.check_purge(m)
        elif self.scenario == "manual":
            self.check_manual(m)
        else:
            self.check_sensors(m)

    def check_purge(self, m):
        p = m.printer
        diameter = m.config.getfloat("extruder", "filament_diameter")
        area = math.pi * (diameter / 2) ** 2
        p["configfile"]["settings"]["extruder"] = {"filament_diameter": diameter}
        p["zmod_ifs"] = {"available": True, "color_limit": 4}
        p["virtual_sdcard"]["is_active"] = False
        p["gcode_move"].update(position={"x": 100., "y": 100., "z": 5.},
                               gcode_position={"x": 100., "y": 100., "z": 5.})
        p["fan_generic fanM106"] = {"speed": 0.35}

        for mode in (0, 1, 2):
            m.variables["use_trash_on_print"] = mode
            for step, count, source, target in ((1, 1, 1, 4), (10, 12, 4, 1), (30, 12, 2, 3)):
                with self.subTest(mode=mode, step=step, count=count):
                    commands = m.render("IFS_PURGE_TEST", FROM=source, TO=target,
                                        STEP=step, COUNT=count)
                    self.assertEqual(commands[:7], [
                        "SAVE_GCODE_STATE NAME=ifs_purge_test", "_SAVE_MOTION_LIMITS",
                        "G90", "M83", "M220 S100", "M221 S100", "G1 Z5 F600"])
                    self.assertEqual([c for c in commands if c.startswith("INSERT_PRUTOK_IFS ")], [
                        f"INSERT_PRUTOK_IFS PRUTOK={source} NEED_STOP=0",
                        f"INSERT_PRUTOK_IFS PRUTOK={target} NEED_STOP=0 TRASH=2"])
                    start = commands.index(f"INSERT_PRUTOK_IFS PRUTOK={target} NEED_STOP=0 TRASH=2") + 1
                    self.assertEqual(commands[start:start + 4], [
                        "G90", "M83", "G1 Z5 F600",
                        f'G1 Y{p["gcode_macro _CLIENT_VARIABLE"]["max_y"]} F3000'])
                    end = commands.index("M400", start)
                    dots = commands[start + 4:end]
                    self.assertEqual(len(dots), count * 4)
                    for i in range(count):
                        xy, lower, extrude, lift = dots[4*i:4*i + 4]
                        self.assertEqual(xy, f"G1 X{20 + 16*i} Y20 F6000")
                        self.assertEqual(lower, "G1 Z0.6 F600")
                        move, z, e, f = extrude.split()
                        self.assertEqual((move, z), ("G1", "Z4"))
                        self.assertTrue(e.startswith("E") and f.startswith("F"))
                        self.assertAlmostEqual(float(e[1:]) * area, step, places=4)
                        self.assertAlmostEqual(float(f[1:]), 204 * area / step, delta=0.051)
                        self.assertEqual(lift, "G1 Z5 F600")
                    self.assertEqual(commands[end:end + 5], [
                        "M400", "M104 S205.0", "SET_FAN_SPEED FAN=fanM106 SPEED=0.35",
                        "_RESTORE_MOTION_LIMITS", "RESTORE_GCODE_STATE NAME=ifs_purge_test MOVE=0"])
                    self.assertFalse(any("use_trash_on_print" in c for c in commands))
                    self.assertTrue(commands[-1].startswith('RESPOND PREFIX="info" MSG="IFS_PURGE_TEST:'))
                    self.assertIn(f"{source} -> {target}", commands[-1])

            # TRASH=2 в режиме калибровки: только подача, без полной продувки.
            short = m.render("_INSERT_PRUTOK_IFS", PRUTOK=4, TRASH=2, NEED_STOP=0,
                             FILAMENT_UNLOAD_BEFORE_CUTTING=2)
            drops = [c for c in short if c.startswith("_SBROS_TRASH_DAVIM ")]
            self.assertEqual(len(drops), 1)
            args = dict(arg.split("=", 1) for arg in drops[0].split()[1:])
            self.assertEqual(args["PRUTOK"], "4")
            self.assertEqual(float(args["FILAMENT_DROP_LENGTH"]), 14.)
            self.assertEqual(args["FILAMENT_DROP_LENGTH_ADD"], "0")
            self.assertEqual(args["FILAMENT_UNLOAD_AFTER_DROP"], "0")
            self.assertNotIn("_CLEAR_REZINA", short)
            wait = "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=218 MAXIMUM=224"
            self.assertLess(short.index(wait), short.index(drops[0]))
            self.assertLess(short.index(drops[0]), short.index("IFS_F23 PRUTOK=4"))
            self.assertNotIn("M104 S0 T0", short)

    def check_manual(self, m):
        self.assertEqual(m.render("IFS_UNLOCK"), ["IFS_F18"])
        self.assertEqual(m.render("_IFS_REMOVE_CURRENT_PRUTOK")[1:], [
            "_G28", "IFS_REMOVE_CURRENT_PRUTOK NEED_TRASH=1 BYPASS_TEMPERATURE_CHECK=1",
            "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0", "IFS_F18", "COLOR"])

        purge = m.render("_PURGE_PRUTOK_IFS", PRUTOK=3, FILAMENT_DROP_LENGTH=45,
                         FILAMENT_DROP_LENGTH_ADD=12, FILAMENT_EXTRUDER_SPEED=240)
        drop = next(c for c in purge if c.startswith("_SBROS_TRASH_DAVIM "))
        self.assertIn("PRUTOK=0", drop)
        self.assertIn("FILAMENT_DROP_LENGTH=45 ", drop)
        self.assertIn("FILAMENT_DROP_LENGTH_ADD=12 ", drop)
        self.assertIn("FILAMENT_EXTRUDER_SPEED=240 ", drop)
        self.assertEqual(purge[1:], ["_G28", drop, "_SBROS_TRASH", "_CLEAR_REZINA"])

        remove = m.render("_REMOVE_PRUTOK_IFS", PRUTOK=3, NEED_STOP=1)
        self.assertEqual(remove[1:], [
            "_G28", "_GOTO_TRASH", "IFS_REMOVE_CURRENT_PRUTOK TEMP=205.0",
            "IFS_F24 PRUTOK=3", "IFS_F11 PRUTOK=3 LEN=1000 SPEED=1200",
            "IFS_F39 PRUTOK=3", "IFS_F112", "IFS_EXTRUDER_SENSOR INFO=1",
            "_SET_EXTRUDER_SLOT SLOT=3", "SET_CURRENT_PRUTOK", "M106 S0", "M104 S0 T0"])
        keep_heat = m.render("_REMOVE_PRUTOK_IFS", PRUTOK=3, NEED_STOP=0)
        self.assertEqual(keep_heat, remove[:-1])

        manual = m.render("_REMOVE_PRUTOK_IFS", PRUTOK=0, TEMP=230, NEED_STOP=0)
        self.assertLess(manual.index("TEMPERATURE_WAIT SENSOR=extruder MINIMUM=228 MAXIMUM=234"),
                        manual.index("G1 E-60 F300"))
        self.assertLess(manual.index("_DISABLE_SENSOR"), manual.index("G1 E-60 F300"))
        self.assertLess(manual.index("G1 E-60 F300"), manual.index("_ENABLE_SENSOR"))
        self.assertFalse(any(c.startswith("IFS_F") for c in manual))
        self.assertNotIn("M104 S0 T0", manual)

    def check_sensors(self, m):
        p = m.printer
        sensor = p["gcode_macro _CLIENT_VARIABLE"]["runout_sensor2"]
        disable = "_SET_FILAMENT_SENSOR SENSOR=ifs_motion_sensor ENABLE=0"
        enable = "_SET_FILAMENT_SENSOR SENSOR=ifs_motion_sensor ENABLE=1"
        self.assertEqual(m.render("_IFS_OFF")[1:], ["SDCARD_ENABLE_FFM ENABLE=0", disable])
        for save, enabled in ((0, 0), (1, 1), (1, 0)):
            m.variables.update(save_filament_sensors=save, ifs_motion_sensor=enabled)
            expected = ["SDCARD_ENABLE_FFM ENABLE=1"]
            if not save or enabled:
                expected.append(enable)
            self.assertEqual(m.render("_IFS_ON")[1:], expected)

        for auto, off, state, expected in (
                (1, True, "standby", ["IFS_AUTOINSERT PRUTOK=3"]),
                (0, True, "standby", []), (1, False, "standby", []),
                (1, True, "printing", [])):
            m.variables["autoinsert"] = auto
            m.host.set_variable("_SCREEN", "off", str(off))
            p["print_stats"]["state"] = state
            self.assertEqual(m.render("_IFS_AUTOINSERT", PRUTOK=3), expected)

        for enabled in (True, False):
            p[sensor] = {"enabled": enabled}
            expected = [f"SET_GCODE_VARIABLE MACRO=_ENABLE_SENSOR VARIABLE=allowed2 VALUE={enabled}"]
            if enabled:
                expected.append(disable)
            expected += ["SET_GCODE_VARIABLE MACRO=_A_CHANGE_FILAMENT VARIABLE=purge VALUE=1", "M400"]
            self.assertEqual(m.render("_RESUME_MOTION_SENSOR"), expected)

        jam = m.render("_PRINT_IFS_MOTION", PAUSE=1)
        self.assertTrue(jam[0].startswith("RESPOND TYPE=error "))
        self.assertTrue(any(c.startswith("_NOTIFY ") and "TYPE=filament" in c for c in jam))
        self.assertEqual(jam[-1], "PAUSE")
        self.assertNotIn("_RESUME_MOTION_SENSOR", jam)
        runout = m.render("_PRINT_IFS_MOTION", PAUSE=0)
        self.assertEqual(runout[-1], "_RESUME_MOTION_SENSOR")
        self.assertNotIn("PAUSE", runout)
        self.assertTrue(any(c.startswith("_NOTIFY ") and "PHOTO=0" in c for c in runout))

        head = m.render("_PRINT_HEAD", INFO=1, CHANNEL=2)
        self.assertTrue(head[0].startswith("RESPOND PREFIX=info "))
        self.assertTrue(all("T2" in c for c in head))
        self.assertTrue(head[-1].startswith("_NOTIFY ") and "TYPE=filament" in head[-1])
        empty = m.render("_PRINT_HEAD", INFO=0, CHANNEL=2)
        self.assertTrue(empty[0].startswith("RESPOND TYPE=error "))
        self.assertTrue(all("T2" not in c for c in empty))
        self.assertTrue(empty[-1].startswith("_NOTIFY ") and "TYPE=filament" in empty[-1])

    def check_cleaning(self, m):
        self.assertEqual(m.render("_GOTO_TRASH", SPEED=12000),
                         ["_PREPARE_GOTO_TRASH_OR_WIPE SPEED=12000",
                          "_GOTO_TRASH_STANDARD SPEED=12000"])
        self.assertEqual(m.render("_PRINT_CLEAR_NOZZLE")[1:], [
            "G1 Z20 F600", "_GOTO_TRASH", "M106 S255",
            "G92 E0", "G1 E20 F400", "G92 E0", "G1 E-3 F1000", "M400",
            "G92 E0", "_CLEAR_REZINA CLEAR_NOZ=1", "_GOTO_TRASH",
            "_CLEAR_REZINA", "M106 S0", "M400"])
        client = m.printer["gcode_macro _CLIENT_VARIABLE"]
        normal = m.render("_CLEAR_REZINA")
        extra = m.render("_CLEAR_REZINA", CLEAR_NOZ=1)
        self.assertEqual(normal[0], "SET_VELOCITY_LIMIT VELOCITY=600 ACCEL=20000")
        self.assertIn("_PREPARE_GOTO_TRASH_OR_WIPE", normal)
        self.assertIn("G1 E-2 F350", normal)
        self.assertEqual(normal[-1], "M400")
        self.assertEqual(extra[:4], normal[:4])
        self.assertEqual(extra[10:], normal[4:])
        self.assertEqual([c.split(";")[0].strip() for c in extra[4:10]],
                         [f"G1 Y{client['custom_park_y']-20} F5000",
                          f"G1 Y{client['custom_park_y']} F5000"] * 3)
        self.assertEqual(m.render("_MOVE_TO_CUT_PREPARE_POSITION", MOVE_SPEED=12000),
                         ["G90", f"G1 Y{client['min_y']} F12000", "G1 X20 F12000"])

    def check_cutting(self, m):
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        pos = {"x": client["min_x"] + 1, "y": client["max_y"] / 2, "z": 5.}
        p["gcode_move"]["gcode_position"] = pos
        self.assertEqual(m.render("_MOVE_TO_NEAREST_EDGE", MOVE_SPEED=12000),
                         ["G90", f"G1 X{client['min_x']} F12000"])
        self.assertEqual(m.render("_PREPARE_GOTO_TRASH_OR_WIPE"), [])
        p["print_stats"]["state"] = "printing"
        self.assertEqual(m.render("_PREPARE_GOTO_TRASH_OR_WIPE", SPEED=12000)[1:],
                         ["_MOVE_TO_NEAREST_EDGE MOVE_SPEED=12000",
                          f"G1 Y{client['max_y']} F12000"])
        self.assertEqual(m.render("_GOTO_TRASH_STANDARD", SPEED=12000)[2:],
                         ["G90", "M400", f"G1 X{client['custom_park_x']} F12000",
                          "M400", f"G1 Y{client['max_y']} F12000",
                          f"G1 Y{client['custom_park_y']} F3000", "M400"])
        pos.update(x=client["custom_park_x"], y=client["custom_park_y"])
        self.assertEqual(m.render("_GOTO_TRASH_STANDARD")[2:], ["M400"])
        self.assertEqual(m.render("_PREPARE_GOTO_TRASH_OR_WIPE"), [])

        m.variables["use_trash_on_print"] = 1
        p["extruder"]["temperature"] = 205.
        commands = m.render("_CUT_PRUTOK", FILAMENT_UNLOAD_BEFORE_CUTTING=2,
                            FILAMENT_UNLOAD_AFTER_CUTTING=7, FILAMENT_EXTRUDER_SPEED=240)
        self.assertEqual(commands[1:7], ["G92 E0", "_DISABLE_SENSOR",
                         "G1 E-2.0 F480.0", "M400", "_ENABLE_SENSOR",
                         "_MOVE_TO_CUT_PREPARE_POSITION"])
        self.assertEqual(commands[-9:], ["G1 Y-7.5 F1800", "G1 X-2.5 F600",
                         "M400", "G92 E0", "_DISABLE_SENSOR", "G1 E-7.0 F480.0",
                         "G1 X20 F1800", "M400", "_ENABLE_SENSOR"])
        p["extruder"]["temperature"] = 190.
        cold = m.render("_CUT_PRUTOK", FILAMENT_UNLOAD_BEFORE_CUTTING=2)
        self.assertNotIn("G1 E-2.0 F600.0", cold)

    def check_preclear(self, m):
        ignore = int(self.screen)
        self.assertEqual(m.render("_START_PRECLEAR"),
                         [f"CLEAR_NOZZLE PRECLEAR=1 IGNORE_TEMP={ignore}"])
        commands = m.render("_START_PRECLEAR", BED=60, EXTRUDER=220)
        self.assertEqual([c.split(";")[0].strip() for c in commands[1:]], [
            "M140 S60.0", "M104 S220.0 T0",
            "TEMPERATURE_WAIT SENSOR=heater_bed MINIMUM=57.0 MAXIMUM=64.0",
            "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=218.0 MAXIMUM=224.0",
            f"CLEAR_NOZZLE PRECLEAR=1 IGNORE_TEMP={ignore}"])
        for temp, low in ((220, 121), (240, 151)):
            m.variables.update(temp_test_min=121, temp_test_max=151)
            commands = m.render("_ORIG_CLEAR_NOZZLE", EXTRUDER_TEMP=temp,
                                PRECLEAR=1, IGNORE_TEMP=1)
            self.assertEqual(commands[1:4], ["_G28", "_GOTO_TRASH", "G1 Z20 F600"])
            self.assertEqual(commands.count("_CLEAR_REZINA CLEAR_NOZ=1"), 2)
            self.assertNotIn("PROBE", commands)
            self.assertIn(f"M104 S{low} T0", [c.split(";")[0].strip() for c in commands])
            self.assertIn(f"TEMPERATURE_WAIT SENSOR=extruder MINIMUM={low-3} MAXIMUM={low+3}", commands)
            self.assertEqual(commands[-3:], ["M106 S0", "G1 Z5 F6000", "M400"])
        self.assertEqual(m.render("_CLEAR_TRAP")[1:], ["CLEAR_NOZZLE"])
        m.printer["gcode_move"]["homing_origin"] = {"z": 0.35}
        for mesh in ("", "test_mesh"):
            m.printer["bed_mesh"] = {"profile_name": mesh}
            commands = [c.split(";")[0].strip() for c in
                        m.render("_ORIG_CLEAR_NOZZLE", EXTRUDER_TEMP=240, BED_TEMP=60)]
            self.assertIn("M140 S60.0", commands)
            self.assertIn("M104 S240.0 T0", commands)
            self.assertEqual(commands.count("PROBE"), 2)
            self.assertEqual(commands.count("_CLEAR_BOARD"), 2)
            self.assertIn("_SET_GCODE_OFFSET_FAST Z=0 FROM=_ORIG_CLEAR_NOZZLE", commands)
            self.assertEqual(commands[-1], "_SET_GCODE_OFFSET_FAST Z=0.35 FROM=_ORIG_CLEAR_NOZZLE")
            self.assertEqual("BED_MESH_CLEAR FROM=_ORIG_CLEAR_NOZZLE" in commands, bool(mesh))
            if mesh:
                self.assertEqual(commands[-2], f"BED_MESH_PROFILE LOAD={mesh} FROM=_ORIG_CLEAR_NOZZLE")

    def check_purge_lines(self, m):
        expected = {
            "_CLEAR1": ["G90", "M83", "G1 E-0.2 F800", "G1 Z3 F6000",
                        "G1 X50 Y220 Z0.25 F4800", "M400", "G1 X70 E3 F900",
                        "G1 X200 E10 F1800", "G0 Y219.6", "G1 X130 E5 F1800", "G92 E0"],
            "_CLEAR2": ["G90", "M83", "G1 E-0.2 F800", "G1 Z3 F6000",
                        "G1 X220 Y0 Z0.2 F6000", "M400", "G1 Z0.2 F1200",
                        "G1 E2 F800", "G1 X130 E9 F1000", "G1 X50 E12.5 F1000",
                        "G1 E-0.2 F800", "G92 E0"],
            "_CLEAR3": ["G90", "M83", "G1 Z3 F6000", "G1 E-0.2 F800",
                        "G1 X190 Y0 Z0.2 F4800", "M400", "G1 X130 E9 F1000",
                        "G1 X50 E12.5 F1000", "G92 E0"],
            "_CLEAR4": ["G90", "M83", "G1 Z3 F6000", "G1 E-1.5 F800",
                        "G1 X220 Y151 F6000", "M400", "G1 E2 F800",
                        "G1 Y151 Z0.2 F4800", "G1 Y71 E9 F1000",
                        "G1 Y11 E12.5 F1000", "G92 E0"],
        }
        for name, commands in expected.items():
            with self.subTest(macro=name):
                self.assertEqual([c.split(";")[0].strip() for c in m.render(name)[1:]],
                                 commands)
