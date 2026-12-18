"""Восстановление печати: проверка диалогов, блокировки и карты."""
import os
from pathlib import Path

from harness import MatrixCase
from motion_model import MotionModel


class RestoreTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        p = m.printer
        p["print_stats"].update(filename="test.gcode", message="test error")
        p["display_status"] = {"progress": 0.4}
        for state in ("printing", "paused", "standby", "complete", "error"):
            p["print_stats"]["state"] = state
            for test in (0, 1):
                commands = m.render("ZRESTORE", TEST=test)
                shell = [c for c in commands if c.startswith("RUN_SHELL_COMMAND")]
                if state in ("printing", "paused"):
                    self.assertEqual(shell, [])
                else:
                    self.assertEqual(shell, ['RUN_SHELL_COMMAND CMD=zrestore PARAMS="test"'
                                             if test else "RUN_SHELL_COMMAND CMD=zrestore"])
        self.assertIn('RUN_SHELL_COMMAND CMD=rm PARAMS="/opt/config/mod_data/klipper_data.json"',
                      m.render("ZRESTORE", TEST=2))
        dialog = m.render("_ZRESTORE")
        for command in ("_ZRESTORE_OK", "_ZRESTORE_DEL", "_ZRESTORE_CANCEL"):
            self.assertTrue(any("|" + command in c for c in dialog))
        self.assertEqual(m.render("_ZRESTORE_OK")[-1], "ZRESTORE")
        self.assertEqual(m.render("_ZRESTORE_DEL")[-1], "ZRESTORE TEST=2")
        self.assertEqual(m.render("_ZRESTORE_CANCEL"),
                         ['RESPOND TYPE=command MSG="action:prompt_end"'])
        p["bed_mesh"]["profiles"] = {"auto": {}, "saved": {}}
        for mesh in ("saved", "missing"):
            commands = m.render("_ZRESTORE_MESH_LOAD", MESH=mesh)
            self.assertEqual(commands[:2], ["BED_MESH_CLEAR FROM=_ZRESTORE_MESH_LOAD", "M400"])
            self.assertEqual(f"BED_MESH_PROFILE LOAD={mesh} FROM=_ZRESTORE_MESH_LOAD" in commands,
                             mesh == "saved")
            self.assertEqual(commands[-1], f"_ZRESTORE_MESH_TEST MESH={mesh}")
        p["bed_mesh"]["profile_name"] = "saved"
        self.assertEqual(m.render("_ZRESTORE_MESH_TEST", MESH="saved"), [])
        profile = "MESH_DATA" if self.screen else "auto"
        self.assertEqual(m.render("_ZRESTORE_MESH_TEST", MESH="missing")[-1],
                         f"BED_MESH_PROFILE LOAD={profile} FROM=_ZRESTORE_MESH_TEST")

        # После восстановления AD5X возвращает штатный канал и перечитывает цвета.
        if m.config.has_section("gcode_macro _AFTER_RESTORE"):
            client = p["gcode_macro _CLIENT_VARIABLE"]
            self.assertEqual(m.render("_AFTER_RESTORE"), [
                "SDCARD_ENABLE_FFM ENABLE=1",
                "SDCARD_SET_CHANNEL CHANNEL=98",
                "GET_ZCOLOR SILENT=1"] if client["ad5x"] else
                ["_ENABLE_SENSOR"] if client["c5pro"] and not self.screen else [])

        if self.profile.repo == "z_c5pro" and not self.screen:
            p["toolhead"]["homed_axes"] = "z"
            p["gcode_move"]["gcode_position"]["z"] = 30.0
            for active in range(-1, 4):
                p["zmod_color"]["active_tool_id"] = active
                for target in range(4):
                    with self.subTest(active=active, target=target):
                        expected = [
                            f"_WAIT_TEMP T={active} EXTRUDER_TEMP=200 BED_TEMP=0 FROM=_PREPARE_RESTORE_TEMP",
                            f"M104 T{active} S120"] if active >= 0 else []
                        expected += ["G90", "G1 Z35.0 F600", "M400", "G28 X Y",
                                     "_DISABLE_SENSOR", f"_T_IN T={target}"]
                        self.assertEqual(m.render("_PREPARE_RESTORE_TEMP", T=target), expected)
                        if active == target:
                            self.assertEqual(m.render("_PREPARE_RESTORE_TEMP"), expected)
            p["zmod_color"]["active_tool_id"] = 2
            p["gcode_move"]["gcode_position"]["z"] = 253.0
            self.assertEqual(m.render("_PREPARE_RESTORE_TEMP", T=1), [
                "_WAIT_TEMP T=2 EXTRUDER_TEMP=200 BED_TEMP=0 FROM=_PREPARE_RESTORE_TEMP",
                "M104 T2 S120", "G90", "G28 X Y", "_DISABLE_SENSOR", "_T_IN T=1"])

        script_path = os.environ.get("ZMOD_RESTORE_SCRIPT")
        family = os.environ.get("ZMOD_RESTORE_FAMILY")
        if not script_path or self.screen or not self.new:
            return
        c5 = self.profile.repo == "z_c5pro"
        if c5 != (family == "c5pro"):
            return
        script = Path(script_path).read_text()
        # Реальный диспетчер Klipper; исполнительные команды на границе
        # оборудования регистрируются как заглушки, а не исполняются на MCU.
        commands = [line.split()[0].upper() for line in script.splitlines()
                    if line.strip() and not line.lstrip().startswith(";")]
        boundaries = set(commands)
        if c5:
            boundaries.remove("_PREPARE_RESTORE_TEMP")
            boundaries.update(("_WAIT_TEMP", "M104", "G90", "G1", "M400",
                               "G28", "_DISABLE_SENSOR", "_T_IN"))
        for active in ((-1, 3) if c5 else (0,)):
            m = self.macros()
            p = m.printer
            p["zmod_color"]["active_tool_id"] = active
            p["toolhead"]["homed_axes"] = "z"
            p["gcode_move"]["gcode_position"]["z"] = 51.
            _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
            model = MotionModel(m, directory, (0., 0., 51., 0.))
            motion_commands = {"G90", "G91", "G1", "G92", "M82", "M83", "M220", "M221"}
            real_boundaries = boundaries - motion_commands
            dispatch = m.host.dispatch
            offset_command = "_SET_GCODE_OFFSET_FAST"
            if offset_command in real_boundaries:
                real_boundaries.remove(offset_command)
                def restore_offset(gcmd):
                    params = dict(item.split("=", 1) for item in
                                  gcmd.get_commandline().split()[1:])
                    parsed = dispatch.create_gcode_command(
                        "SET_GCODE_OFFSET", gcmd.get_commandline(), params)
                    model.gcode_move.cmd_SET_GCODE_OFFSET(parsed)
                dispatch.ready_gcode_handlers[offset_command] = restore_offset
            trace = m.host.execute(script, boundaries=real_boundaries)
            position = model.gcode_move.get_status()["gcode_position"]
            for actual, expected in zip(position[:3], (10., 20., 30.)):
                self.assertAlmostEqual(actual, expected)
            self.assertTrue(model.moves)
            if c5:
                self.assertTrue(all(pos[2] >= 51. for pos, _ in model.moves[:-1]))
            failures = ["M23", "M26"]
            if c5:
                failures.extend(("_WAIT_TEMP", "G28", "_T_IN"))
            for failure in failures:
                if failure == "_WAIT_TEMP" and active == -1 and failure not in commands:
                    continue
                def fail(gcmd):
                    raise gcmd.error("Ошибка восстановления")
                dispatch.ready_gcode_handlers[failure] = fail
                with self.assertLogs(level="WARNING") as logs:
                    with self.assertRaisesRegex(m.host.command_error, "Ошибка восстановления"):
                        m.host.execute(script, boundaries=real_boundaries - {failure})
                self.assertTrue(all(record.getMessage() == "Ошибка восстановления"
                                    for record in logs.records))
                self.assertNotIn("M24", [name for _, name, _ in m.host.trace])
            names = [name for _, name, _ in trace]
            # Мутации последовательности C-генератора: проверяем, что
            # контракт отвергает пропуск и перестановку критических команд.
            def check_order(sequence):
                self.assertLess(sequence.index("M23"), sequence.index("M26"))
                self.assertLess(sequence.index("M26"), sequence.index("M24"))
                if c5:
                    self.assertLess(sequence.index("_T_IN"), sequence.index("M24"))
            check_order(names)
            for missing in ("M23", "M26", "M24") + (("_T_IN",) if c5 else ()):
                with self.assertRaises((AssertionError, ValueError)):
                    check_order([name for name in names if name != missing])
            swapped = names.copy()
            a, b = swapped.index("M26"), swapped.index("M24")
            swapped[a], swapped[b] = swapped[b], swapped[a]
            with self.assertRaises(AssertionError):
                check_order(swapped)
            self.assertLess(names.index("M23"), names.index("M26"))
            self.assertLess(names.index("M26"), names.index("M24"))
            if c5:
                self.assertIn(("boundary", "_T_IN", "_T_IN T=2"), trace)
                self.assertLess(names.index("_T_IN"), names.index("M24"))
