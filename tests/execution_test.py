"""Вложенные макросы и переходы состояния через диспетчер Klipper."""
import configparser
import importlib
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, MatrixCase, load_module


class ExecutionTest(MatrixCase):
    def runTest(self):
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        m = self.macros()
        cfg, screen = m.config, self.screen
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            variables_file = Path(path) / "variables.cfg"
            shutil.copy2(tree.data / "variables.cfg", variables_file)
            variables = configparser.ConfigParser(interpolation=None)
            variables.read(variables_file)
            for name, value in self.save_variables.items():
                variables.set("Variables", name, repr(value))
            with variables_file.open("w") as output:
                variables.write(output)
            self.check_execution(m, cfg, tree, directory, screen, variables_file)

    def check_execution(self, m, cfg, tree, directory, screen, variables_file):
        host = m.host
        dispatch = host.dispatch
        for section, macro in host.objects.items():
            if section.startswith("gcode_macro "):
                def record(context, action=macro.template.run_gcode_from_command, alias=macro.alias):
                    action(context)
                    host.chained.add(alias)
                macro.template.run_gcode_from_command = record
        p = m.printer
        calls = []
        heaters = {"heater_bed": 60., "extruder": 210., "chamber_heater": 0.}
        sd = SimpleNamespace(
            is_active=lambda: p["print_stats"]["state"] == "printing",
            get_status=lambda _: p["virtual_sdcard"],
            sdcard_dirname=str(tree.root),
            do_pause=lambda: p["print_stats"].update(state="paused"),
            do_resume=lambda: p["print_stats"].update(state="printing"),
            do_cancel=lambda: p["print_stats"].update(state="cancelled"),
        )
        host.objects["virtual_sdcard"] = sd
        host.objects["webhooks"] = SimpleNamespace(register_endpoint=lambda *args: None)
        host.objects["aio_executor"] = SimpleNamespace(
            allocate_executor=lambda _: SimpleNamespace(submit=lambda func, *args: func(*args)))
        cfg.set("save_variables", "filename", str(variables_file))
        save_module = load_module(directory, "extras/save_variables.py")
        host.objects["save_variables"] = save_module.load_config(host.section(cfg, "save_variables"))
        pause_module = load_module(directory, "extras/pause_resume.py")
        pause = pause_module.load_config(host.section(cfg, "pause_resume"))
        host.objects["pause_resume"] = pause
        mod_dir = (DEPS / tree.profile.repo / ".shell" if directory.is_relative_to(DEPS)
                   else directory / "extras")
        zmod_module = load_module(mod_dir, "zmod.py")
        host.objects["zmod"] = zmod_module.load_config(host.section(cfg, "zmod"))
        p["print_stats"].update(state="printing", info={"current_layer": 1})
        p["gcode_move"].update(speed_factor=1.0, gcode_position={"x": 20., "y": 30., "z": 5., "e": 0.},
                               speed=40., homing_origin={"x": 0., "y": 0., "z": 0.},
                               absolute_coordinates=True)
        p["toolhead"].update(extruder="extruder", max_velocity=300., max_accel=5000.,
                             square_corner_velocity=5.)
        p["extruder"] = {"target": 210., "can_extrude": True}
        for index in range(1, 4):
            p[f"extruder{index}"] = {"target": 0., "can_extrude": False}
        p["heater_bed"] = {"target": 60.}
        p["fan_generic fanM106"] = {"speed": 0.5}
        settings = p["configfile"]["settings"]
        settings["pause_resume"] = {"recover_velocity": pause.recover_velocity}
        settings["idle_timeout"] = {"timeout": cfg.getfloat("idle_timeout", "timeout")}
        settings["printer"]["kinematics"] = cfg.get("printer", "kinematics")
        p["idle_timeout"] = {"state": "Printing"}
        p["mcu"] = {"mcu_version": "test"}
        p["gcode_button check_level_pin"] = {"state": "PRESSED"}
        client = p["gcode_macro _CLIENT_VARIABLE"]
        sensor = client.get("runout_sensor", "")
        if sensor:
            p[sensor] = {"enabled": True, "filament_detected": True}
        fail_bed_wait = False

        def hardware(gcmd):
            name = gcmd.get_command()
            args = gcmd.get_command_parameters()
            calls.append((name, args, gcmd.get_raw_command_parameters()))
            if name == "SET_HEATER_TEMPERATURE":
                heaters[gcmd.get("HEATER")] = gcmd.get_float("TARGET")
            elif name == "M140":
                heaters["heater_bed"] = gcmd.get_float("S")
            elif name == "TURN_OFF_HEATERS":
                heaters.update(dict.fromkeys(heaters, 0.))
            elif name == "TEMPERATURE_WAIT" and fail_bed_wait and args["SENSOR"] == "heater_bed":
                raise gcmd.error("Ошибка нагрева стола")
            elif name in ("SET_GCODE_OFFSET", "_SET_GCODE_OFFSET"):
                origin = p["gcode_move"]["homing_origin"]
                for axis in ("x", "y", "z"):
                    if axis.upper() in args:
                        origin[axis] = float(args[axis.upper()])
                    elif axis.upper() + "_ADJUST" in args:
                        origin[axis] += float(args[axis.upper() + "_ADJUST"])

        # К регистратору подключаются реальные макросы и pause_resume.
        # Команды исполнительных устройств останавливаются на их границе.
        stubs = ("RESPOND", "UPDATE_DELAYED_GCODE", "RUN_SHELL_COMMAND",
                 "M400", "G1", "G90", "M82", "M83", "ZCONTROL_ON", "ZCONTROL_OFF", "ZCONTROL_Z",
                 "M140", "SET_HEATER_TEMPERATURE", "TEMPERATURE_WAIT", "TURN_OFF_HEATERS",
                 "SET_FAN_SPEED", "SET_IDLE_TIMEOUT", "SAVE_GCODE_STATE",
                 "RESTORE_GCODE_STATE", "_T_GOTO_TRASH", "SET_FILAMENT_SENSOR",
                 "M104", "M106", "M220", "M221", "SET_VELOCITY_LIMIT", "SET_SKEW",
                 "EXCLUDE_OBJECT_DEFINE", "G92", "SET_GCODE_OFFSET", "ZCONTROL_AUTO",
                 "LOAD_CELL_TARE", "SET_INPUT_SHAPER", "SDCARD_ENABLE_FFM", "TEST_AFTER_START",
                 "SET_SERVO", "_T_IN", "_T_OUT", "IFS_F18",
                 "IFS_MOTION_ON", "IFS_SWITCH_ON", "QUERY_PROBE",
                 "FLASHFORGE_LOAD_CELL_TARE", "RESET_FILAMENT_SENSOR", "SET_PIN", "G4",
                 "_CHANGE_FILAMENT", "_T_CHANGE_FILAMENT", "SDCARD_SET_PAUSE_STATE",
                 "SDCARD_CLEAR_REFUELLING", "M114")
        for name in stubs:
            if name not in dispatch.ready_gcode_handlers:
                dispatch.register_command(name, hardware)
        aliases = {"PAUSE", "RESUME", "CANCEL_PRINT", "SET_FAN_SPEED", "SET_IDLE_TIMEOUT",
                   "SAVE_GCODE_STATE", "SET_FILAMENT_SENSOR", "SET_GCODE_OFFSET"}
        for callback in host.handlers["klippy:connect"]:
            owner = callback.__self__
            if owner is pause or getattr(owner, "alias", None) in aliases:
                callback()
        host.send_event("klippy:ready")

        dispatch.run_script("SAVE_ZMOD_DATA MESH_TEST=2")
        dispatch.run_script("ZLOAD_VARIABLE")
        self.assertEqual(host.objects["save_variables"].get_status(0)["variables"]["mesh_test"], 2)
        calls.clear()

        dispatch.run_script("PAUSE")
        if screen:
            self.assertTrue(any(name == "RUN_SHELL_COMMAND" and 'PARAMS="M25"' in raw
                                for name, _, raw in calls))
            dispatch.run_script("RESUME")
            self.assertTrue(any(name == "RUN_SHELL_COMMAND" and 'PARAMS="M24"' in raw
                                for name, _, raw in calls))
        else:
            self.assertTrue(pause.is_paused)
            self.assertEqual(p["print_stats"]["state"], "paused")
            dispatch.run_script("PAUSE")
            self.assertEqual(sum(name == "SAVE_GCODE_STATE" and params.get("NAME") == "PAUSE_STATE"
                                 for name, params, _ in calls), 1)
            last_temp = host.objects["gcode_macro RESUME"].variables["last_extruder_temp"]
            self.assertEqual((last_temp["heater_bed_temp"], last_temp["temp"]), (60., 210.))

            calls.clear()
            if sensor:
                p[sensor]["filament_detected"] = False
                dispatch.run_script("RESUME")
                self.assertTrue(pause.is_paused)
                p[sensor]["filament_detected"] = True
                calls.clear()
            dispatch.run_script("RESUME")
            self.assertFalse(pause.is_paused)
            self.assertEqual(p["print_stats"]["state"], "printing")
            names = [name for name, _, _ in calls]
            self.assertLess(names.index("TEMPERATURE_WAIT"), names.index("RESTORE_GCODE_STATE"))
            self.assertEqual(heaters["extruder"], 210.)
            if client["c5pro"]:
                dock, = [params for name, params, _ in calls if name == "_T_IN"]
                self.assertEqual(int(dock["T"]), 0)

        if tree.profile.machine == "Creator5Pro" and not screen:
            calls.clear()
            dispatch.run_script("M191 S50 R40")
            wait, = [params for name, params, _ in calls if name == "TEMPERATURE_WAIT"]
            self.assertEqual(wait["SENSOR"], "heater_generic chamber_heater")
            self.assertEqual(float(wait["MINIMUM"]), 40.)
            self.assertEqual(heaters["chamber_heater"], 50.)
            calls.clear()
            reason = ("Недопустимая температура камеры: 60.0" if self.lang == "ru"
                      else "Invalid chamber temperature: 60.0")
            before = dict(heaters)
            with self.expect_command_error(host.command_error, reason, "_T_HEATER"):
                dispatch.run_script("M191 S50 R60")
            self.assertEqual(calls, [])
            self.assertEqual(heaters, before)

        for state in ("printing", "paused"):
            p["print_stats"]["state"] = state
            if screen:
                dispatch.run_script("SET_GCODE_VARIABLE MACRO=_CANCEL_PRINT VARIABLE=cancel_send VALUE=0")
            pause.is_paused = pause.sd_paused = state == "paused"
            heaters.update(heater_bed=60., extruder=210.)
            calls.clear()
            mod = host.objects["zmod"]
            mod._print_pending = ("START_PRINT",)
            dispatch.run_script("CANCEL_PRINT")
            self.assertIsNone(mod._print_pending)
            self.assertFalse(pause.is_paused)
            self.assertEqual(p["print_stats"]["state"], "cancelled")
            self.assertEqual(set(heaters.values()), {0.})
            if screen:
                to_screen = [raw for name, _, raw in calls if name == "RUN_SHELL_COMMAND"
                             and 'PARAMS="M26"' in raw]
                self.assertEqual(len(to_screen), 1)
                calls.clear()
                dispatch.run_script("CANCEL_PRINT")
                self.assertFalse(any(name == "RUN_SHELL_COMMAND" and 'PARAMS="M26"' in raw
                                     for name, _, raw in calls))

        for state in ("printing", "paused"):
            p["print_stats"]["state"] = state
            calls.clear()
            with self.expect_command_error(
                    host.command_error, "Spaghetti restart is not allowed during printing or pause",
                    "_SPAGHETTI_RESTART"):
                dispatch.run_script("_SPAGHETTI_RESTART")
            self.assertEqual(calls, [])
        p["print_stats"]["state"] = "standby"

        if not screen and client["ad5x"]:
            p["zmod_ifs"] = {"available": False}
            for state in ("printing", "paused", "standby"):
                p["print_stats"]["state"] = state
                calls.clear()
                if state in ("printing", "paused"):
                    reason = ("Остановите печать перед калибровкой" if self.lang == "ru"
                              else "Stop the print before calibration")
                else:
                    reason = "Нужен IFS" if self.lang == "ru" else "IFS is required"
                with self.expect_command_error(
                        host.command_error, "IFS_PURGE_TEST: " + reason, "IFS_PURGE_TEST"):
                    dispatch.run_script("IFS_PURGE_TEST FROM=1 TO=2")
                self.assertEqual(calls, [])
                self.assertEqual(p["print_stats"]["state"], state)
            dispatch.run_script("_A_CHANGE_FILAMENT CHANNEL=2 RESTORE_POSITION=0")
            change, = [params for name, params, _ in calls if name == "_CHANGE_FILAMENT"]
            self.assertEqual(int(change["CHANNEL"]), 2)
            last_data = host.objects["gcode_macro END_CHANGE_FILAMENT"].variables["last_data"]
            self.assertEqual(last_data["channel"], 2)

        if not screen and client["c5pro"]:
            calls.clear()
            dispatch.run_script("_A_CHANGE_FILAMENT T=0")
            self.assertIn("SDCARD_CLEAR_REFUELLING", [name for name, _, _ in calls])
            self.assertNotIn("_T_CHANGE_FILAMENT", [name for name, _, _ in calls])
            calls.clear()
            dispatch.run_script("_A_CHANGE_FILAMENT T=2")
            change, = [params for name, params, _ in calls if name == "_T_CHANGE_FILAMENT"]
            self.assertEqual(int(change["T"]), 2)

        if not client["ad5m"]:
            self.check_afc(m, cfg, mod_dir, variables_file.parent / "file.json")

        if not screen and not client["c5pro"]:
            dispatch.run_script("SET_GCODE_OFFSET Z=0.15")
            dispatch.run_script("ZLOAD_VARIABLE")
            saved = host.objects["save_variables"].get_status(0)["variables"]
            self.assertAlmostEqual(saved["gcode_offsets"]["z"], 0.15)
            p["gcode_move"]["homing_origin"]["z"] = 0.
            dispatch.run_script("LOAD_GCODE_OFFSET")
            self.assertAlmostEqual(p["gcode_move"]["homing_origin"]["z"], 0.15)

        if client["ad5m"]:
            # Головка уже припаркована, карта загружена. Прерывание ожидания
            # имитирует ошибку команды нагрева, которую передаёт Klipper.
            p["toolhead"]["homed_axes"] = "xyz"
            host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
            dispatch.run_script("SAVE_ZMOD_DATA MESH_TEST=0 CLEAR=_CLEAR1 DISABLE_PRIMING=1")
            start = "START_PRINT BED_TEMP=60 EXTRUDER_TEMP=210"
            calls.clear()
            fail_bed_wait = True
            with self.expect_command_error(host.command_error, "Ошибка нагрева стола"):
                dispatch.run_script(start)
            self.assertIn("TEMPERATURE_WAIT", [name for name, _, _ in calls])
            self.assertNotIn("TEST_AFTER_START", [name for name, _, _ in calls])
            self.assertNotIn("SET_INPUT_SHAPER", [name for name, _, _ in calls])
            calls.clear()
            fail_bed_wait = False
            dispatch.run_script(start)
            names = [name for name, _, _ in calls]
            self.assertLess(names.index("TEMPERATURE_WAIT"), names.index("SET_INPUT_SHAPER"))
            self.assertEqual(names[-1], "TEST_AFTER_START")


    def check_afc(self, m, cfg, mod_dir, mapping):
        host = m.host
        dispatch = host.dispatch
        package = ModuleType("test_zmod_extras")
        package.__path__ = [str(mod_dir)]
        sys.modules[package.__name__] = package
        try:
            module = importlib.import_module("test_zmod_extras.zmod_afc")
        finally:
            for name in (package.__name__, "test_zmod_extras.zmod_color", "test_zmod_extras.zmod_afc"):
                sys.modules.pop(name, None)
        color = SimpleNamespace(color_limit=4,
                                get_status=lambda _: {"slots": [], "valid_types": ["PLA", "?"]})
        host.objects["zmod_color"] = color
        callbacks = []
        host.reactor.register_callback = callbacks.append
        dispatch.run_script("SAVE_VARIABLE VARIABLE=afc VALUE=1")
        afc = module.load_config(host.section(cfg, "zmod_afc"))
        with patch.object(module, "FILE_CONFIG", str(mapping)), patch.object(afc, "_fetch_spool") as fetch:
            afc._ready()
            afc._refresh(1.)
            dispatch.run_script("SET_MAP LANE=lane3 MAP=T0")
            self.assertEqual(json.loads(mapping.read_text()), [3, 2, 3, 4])
            with self.assertLogs(level=logging.WARNING) as log, self.assertRaisesRegex(
                    host.command_error, r"unknown lane"):
                dispatch.run_script("SET_MAP LANE=lane9 MAP=T0")
            for record in log.records:
                self.assertIn("unknown lane", record.getMessage())
                self.assertIsNone(record.exc_info)
            self.assertEqual(json.loads(mapping.read_text()), [3, 2, 3, 4])
            dispatch.run_script("SET_SPOOL_ID LANE=lane3 SPOOL_ID=27")
            fetch.assert_called_once_with(3, 27)
            callbacks.pop()(1.)
            variables = host.objects["save_variables"]
            self.assertEqual(variables.allVariables["afc_spool_lane3"], 27)
            dispatch.run_script("SET_SPOOL_ID LANE=lane3 SPOOL_ID=0")
            callbacks.pop()(1.)
            self.assertNotIn(3, afc.spools)
            self.assertEqual(variables.allVariables["afc_spool_lane3"], 0)
