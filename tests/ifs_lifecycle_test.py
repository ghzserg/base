"""Сквозная смена прутка AD5X с реальными zmod_color и zmod_ifs."""
import importlib
import json
import logging
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, MatrixCase, load_module
from sd_source import virtual_sd_source
from historical_test import ContractViolation, Mutation, mutate_config
from motion_model import MotionModel
from printer_boot import PrinterClock, load_persistent_state, seed_variables
from tenz_model import TenzModel


IFS_LIFECYCLE_MUTATIONS = (
    Mutation("ifs_finish_wrong_channel", "искусственная / канал VirtualSD",
             "different", "AD5X", False, "gcode_macro END_CHANGE_FILAMENT",
             "SDCARD_SET_CHANNEL CHANNEL={last_data.channel}",
             "SDCARD_SET_CHANNEL CHANNEL=0", "ifs.channel"),
    Mutation("ifs_finish_no_refuel_clear", "искусственная / завершение смены",
             "different", "AD5X", False, "gcode_macro END_CHANGE_FILAMENT",
             "SDCARD_CLEAR_REFUELLING", "", "ifs.refuelling"),
    Mutation("ifs_finish_no_heat_restore", "искусственная / температура",
             "different", "AD5X", False, "gcode_macro END_CHANGE_FILAMENT",
             "last_data.temp | int != 0 and use_trash_on_print != 2",
             "false", "ifs.temperature"),
    Mutation("ifs_same_no_position_restore", "искусственная / возврат после T",
             "same", "AD5X", False, "gcode_macro END_CHANGE_FILAMENT",
             "_RESTORE_POSITION_AFTER_FILAMENT_CHANGE", "", "ifs.position"),
    Mutation("ifs_afc_cancel_no_base", "искусственная / отмена печати AFC",
             "sd_full_print_afc_cancel_reset", "AD5X", False, "gcode_macro CANCEL_PRINT",
             "CANCEL_PRINT_BASE", "", "ifs.afc_cancel"),
)


class IfsLifecycleTest(MatrixCase):
    SCENARIOS = (
        ("different", {"use_trash_on_print": 1}),
        ("same", {"use_trash_on_print": 1}),
        ("forced", {"use_trash_on_print": 1, "always_full_color_change": 1}),
        ("unload_stuck", {"use_trash_on_print": 1}),
        ("load_missing", {"use_trash_on_print": 1}),
        ("trash0_first", {"use_trash_on_print": 0}),
        ("trash0_later", {"use_trash_on_print": 0}),
        ("trash2", {"use_trash_on_print": 2}),
        ("sd_success", {"use_trash_on_print": 1}),
        ("sd_unload_failure", {"use_trash_on_print": 1}),
        ("sd_full_print", {"use_trash_on_print": 1, "disable_priming": 1,
                           "clear": "_CLEAR1", "mesh_test": 0, "force_md5": 0,
                           "load_zoffset": 0, "remove_filament": 0}),
        ("sd_full_print_afc_keep", {"use_trash_on_print": 1, "disable_priming": 1,
                                    "clear": "_CLEAR1", "mesh_test": 0, "force_md5": 0,
                                    "load_zoffset": 0, "remove_filament": 0,
                                    "afc": 1, "afc_reset": 0}),
        ("sd_full_print_afc_reset", {"use_trash_on_print": 1, "disable_priming": 1,
                                     "clear": "_CLEAR1", "mesh_test": 0, "force_md5": 0,
                                     "load_zoffset": 0, "remove_filament": 0,
                                     "afc": 1, "afc_reset": 1}),
        ("sd_full_print_afc_cancel_keep", {"use_trash_on_print": 1, "disable_priming": 1,
                                           "clear": "_CLEAR1", "mesh_test": 0, "force_md5": 0,
                                           "load_zoffset": 0, "remove_filament": 0,
                                           "afc": 1, "afc_reset": 0}),
        ("sd_full_print_afc_cancel_reset", {"use_trash_on_print": 1, "disable_priming": 1,
                                            "clear": "_CLEAR1", "mesh_test": 0, "force_md5": 0,
                                            "load_zoffset": 0, "remove_filament": 0,
                                            "afc": 1, "afc_reset": 1}),
    )

    def runTest(self, mutation=None):
        if self.profile.repo != "z_ad5x" or self.screen:
            self.skipTest("Механизм IFS Z-Mod используется на AD5X без родного экрана")
        if mutation is None:
            m = self.macros()
        else:
            original = self.context.config

            def config(*args):
                tree, cfg, directory = original(*args)
                cfg = deepcopy(cfg)
                mutate_config(cfg, mutation)
                return tree, cfg, directory

            with patch.object(self.context, "config", config):
                m = self.macros()
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        module_path = DEPS / "z_ad5x/.shell" if self.new else directory / "extras"
        for name in ("zmod_color.py", "zmod_ifs.py", "zmod_afc.py"):
            self.assertEqual((module_path / name).read_bytes(),
                             (DEPS / "z_ad5x/.shell" / name).read_bytes())
        package = ModuleType("test_ifs_lifecycle_extras")
        package.__path__ = [str(module_path)]
        sys.modules[package.__name__] = package
        try:
            color_module = importlib.import_module(package.__name__ + ".zmod_color")
            ifs_module = importlib.import_module(package.__name__ + ".zmod_ifs")
            afc_module = importlib.import_module(package.__name__ + ".zmod_afc")
            with tempfile.TemporaryDirectory(dir=self.context.work) as path:
                work = Path(path)
                native = work / "Adventurer5M.json"
                native.write_text(json.dumps({
                    "general": {"printerSerialNumber": "TEST", "lanCode": "TEST"},
                    "FFMInfo": {"channel": 2, "ffmType1": "PLA", "ffmType2": "PLA",
                                "ffmType3": "PLA", "ffmType4": "PETG"}}))
                mapping = work / "file.json"
                mapping.write_text("[2, 4, 1, 3]")
                material = work / "filament.json"
                material.write_text(json.dumps({"default": ifs_module.DEFAULT_FILAMENT_SETTINGS}))
                with patch.multiple(color_module, FFCONFIG=str(native), FILE_CONFIG=str(mapping)), \
                        patch.multiple(ifs_module, FFCONFIG=str(native), FILE_CONFIG=str(mapping),
                                       TYPECONFIG=str(material)), \
                        patch.object(afc_module, "FILE_CONFIG", str(mapping)):
                    self.check_lifecycle(m, tree, directory, color_module, ifs_module, native, afc_module)
        finally:
            for name in tuple(sys.modules):
                if name == package.__name__ or name.startswith(package.__name__ + "."):
                    sys.modules.pop(name, None)

    def check_lifecycle(self, m, tree, directory, color_module, ifs_module, native, afc_module):
        host, p = m.host, m.printer
        dispatch = host.dispatch
        target = 0 if self.scenario in ("same", "forced") else 1
        spool = 2 if target == 0 else 4
        initial = (100., 110., 12., 0.)
        model = MotionModel(m, directory, initial)
        clock = PrinterClock()
        clock.bind(host.reactor)
        p["toolhead"].update(max_velocity=300., max_accel=5000., square_corner_velocity=5.)
        layer = 1 if self.scenario == "trash0_first" else 3
        trash_mode = m.variables["use_trash_on_print"]
        p["print_stats"].update(state="printing", info={"current_layer": layer})
        p["extruder"] = {"target": 210., "temperature": 210., "can_extrude": True}
        p["fan_generic fanM106"] = {"speed": .5}
        sensors = {}
        for name in ("head_switch_sensor", "ifs_motion_sensor"):
            sensors[name] = {"enabled": True, "filament_detected": True}
            for prefix in ("filament_switch_sensor ", "filament_motion_sensor ",
                           "zmod_ifs_switch_sensor ", "zmod_ifs_motion_sensor "):
                p[prefix + name] = sensors[name]
        host.objects["save_variables"] = SimpleNamespace(
            allVariables=m.variables, get_status=lambda _: {"variables": m.variables})
        color = color_module.load_config(host.section(m.config, "zmod_color"))
        host.objects["zmod_color"] = color
        ifs = ifs_module.load_config(host.section(m.config, "zmod_ifs"))
        host.objects["zmod_ifs"] = ifs
        color.ifs = ifs.ifs = True
        color.zmod_ifs = ifs
        color.lang = ifs.lang = self.lang
        self.assertFalse(ifs.sensor_thread.is_alive())
        present = True
        physical_channel = 2
        failed_feed = False
        sd_scenario = self.scenario.startswith("sd_")
        full_print = self.scenario.startswith("sd_full_print")
        afc_enabled = self.scenario.startswith("sd_full_print_afc_")
        assigned = [2, 4, 1, 3]
        mapping = native.with_name("file.json")
        if afc_enabled:
            color.orca_lanes = False  # Сеть Moonraker вне стенда.
        unload_stuck = self.scenario in ("unload_stuck", "sd_unload_failure")
        adc = SimpleNamespace(get_last_value=lambda: (10., .8 if present else .5))
        color.query_adc = ifs.query_adc = SimpleNamespace(
            adc={"temperature_sensor filamentValue": adc})
        uart = []
        calls = []
        responses = []
        dispatch.register_output_handler(responses.append)

        def exchange(command, **kwargs):
            nonlocal present, physical_channel, failed_feed
            uart.append(command)
            if command == "F13":
                state = (ifs_module.FFS_STATUS_ZAGRUZKA
                         + (spool - 1) * ifs_module.FFS_STATUS_DELTA
                         if failed_feed else ifs_module.FFS_STATUS_READY)
                silk = 15 & ~(1 << (spool - 1)) if failed_feed else 15
                return (f"FFS_state: {state} silk_state: {silk} "
                        f"chan: {physical_channel} "
                        "ffs_channels_insert: 15 stall_state: 0 channel_count: 4")
            if command.startswith("F11 "):
                if not unload_stuck:
                    present = False
            elif command.startswith("F10 "):
                physical_channel = int(command.split()[1][1:])
                failed_feed = self.scenario == "load_missing"
                present = not failed_feed
            elif command == "F112":
                failed_feed = False
            return kwargs.get("result")

        ifs.send_command_and_wait = exchange
        # До начала печати уже получен первый штатный F13.
        ifs.ifs_data.update_from_string(exchange("F13"))

        def check_afc(expected, active=None):
            # Между запросами статуса проходит секунда виртуального времени.
            clock.pause(clock.now + 1.)
            status = host.objects["AFC"].get_status(clock.now)
            if json.loads(mapping.read_text()) != expected:
                raise ContractViolation("ifs.afc_map", f"Неверная карта AFC: {mapping.read_text()}")
            for i in range(1, 5):
                lane = host.objects[f"AFC_lane lane{i}"].get_status(clock.now)
                self.assertEqual(lane["map"], [f"T{t}" for t, slot in enumerate(expected) if slot == i])
                if active is not None:
                    self.assertEqual(lane["tool_loaded"], i == active)
            if active is not None:
                self.assertEqual(status["current_lane"], f"lane{active}")

        def hardware(gcmd):
            name = gcmd.get_command()
            args = gcmd.get_command_parameters()
            calls.append((name, args))
            if name in ("M104", "SET_HEATER_TEMPERATURE"):
                temp = gcmd.get_float("S" if name == "M104" else "TARGET")
                p["extruder"].update(target=temp, temperature=temp, can_extrude=temp >= 170)
            elif name == "M140":
                temp = gcmd.get_float("S")
                p["heater_bed"].update(target=temp, temperature=temp)
            elif name == "TEMPERATURE_WAIT":
                heater = p[gcmd.get("SENSOR")]
                self.assertGreaterEqual(heater["temperature"], gcmd.get_float("MINIMUM", float("-inf")))
                self.assertLessEqual(heater["temperature"], gcmd.get_float("MAXIMUM", float("inf")))
            elif name == "TURN_OFF_HEATERS":
                for heater in ("extruder", "heater_bed"):
                    p[heater].update(target=0., temperature=25., can_extrude=False)
            elif name == "SD_TEST_MARK":
                self.assertEqual(pause.v_sd.cmd_from_sd, True)
                marks.append((gcmd.get_int("ID"), tuple(model.position),
                              physical_channel, pause.v_sd.file_position))
                if full_print:
                    self.assertEqual(stats.state, "printing")
                    if afc_enabled:
                        check_afc(assigned, 2 if gcmd.get_int("ID") == 1 else 4)
                    status = model.gcode_move.get_status()
                    print_marks.append((tuple(status["gcode_position"]),
                                        p["extruder"]["target"], p["heater_bed"]["target"],
                                        status["absolute_coordinates"], status["absolute_extrude"]))
            elif name == "_SET_FAN_SPEED":
                fan = gcmd.get("FAN")
                if not full_print:
                    self.assertEqual(fan, "fanM106")
                p.setdefault("fan_generic " + fan, {})["speed"] = gcmd.get_float("SPEED")
            elif name == "_SET_FILAMENT_SENSOR":
                sensors[gcmd.get("SENSOR")]["enabled"] = bool(gcmd.get_int("ENABLE"))
            elif name == "SET_VELOCITY_LIMIT":
                for arg, key in (("VELOCITY", "max_velocity"), ("ACCEL", "max_accel"),
                                 ("SQUARE_CORNER_VELOCITY", "square_corner_velocity")):
                    if arg in args:
                        p["toolhead"][key] = gcmd.get_float(arg)
            elif name == "PAUSE":
                p["print_stats"]["state"] = "paused"

        # Только аппаратные команды и внешние границы SD/паузы. M106 и
        # SET_FAN_SPEED остаются реальными макросами с настоящим rename_existing.
        boundaries = ("M400", "RESPOND", "M104", "G4", "SET_HEATER_TEMPERATURE",
                      "TEMPERATURE_WAIT", "_SET_FILAMENT_SENSOR", "SET_VELOCITY_LIMIT",
                      "IFS_MOTION_ON", "IFS_SWITCH_ON")
        if sd_scenario:
            boundaries += ("M140", "ZCONTROL_ON", "ZCONTROL_OFF", "UPDATE_DELAYED_GCODE",
                           "SD_TEST_MARK")
        else:
            boundaries += ("SDCARD_SET_CHANNEL", "SDCARD_CLEAR_REFUELLING",
                           "SDCARD_ENABLE_FFM", "PAUSE")
        if full_print:
            boundaries = tuple(name for name in boundaries
                               if name not in ("ZCONTROL_ON", "ZCONTROL_OFF"))
        for name in boundaries:
            if name in dispatch.ready_gcode_handlers:
                dispatch.register_command(name, None)
            dispatch.register_command(name, hardware)
        dispatch.register_command("SET_FAN_SPEED", hardware)
        for callback in host.handlers["klippy:connect"]:
            if getattr(callback.__self__, "alias", None) == "SET_FAN_SPEED":
                callback()
        if full_print:
            # Не заменяем зарегистрированные команды IFS или макросы.
            # Системные службы и MCU остаются аппаратными границами.
            for name in ("RUN_SHELL_COMMAND", "SET_SKEW", "SET_INPUT_SHAPER",
                         "TURN_OFF_HEATERS", "M107", "QUERY_PROBE", "RESET_FILAMENT_SENSOR",
                         "SET_PIN", "SET_LED", "TEST_AFTER_START"):
                if name not in dispatch.ready_gcode_handlers:
                    dispatch.register_command(name, hardware)
        if sd_scenario:
            # PrintStats и PauseResume из соответствующего Klipper,
            # VirtualSD именно из модификации AD5X, не из форка Klipper.
            cfg = m.config
            p["heater_bed"] = {"target": 60., "temperature": 60.}
            p["idle_timeout"] = {"state": "Printing"}
            p["configfile"]["settings"]["idle_timeout"] = {
                "timeout": cfg.getfloat("idle_timeout", "timeout")}
            host.objects["webhooks"] = SimpleNamespace(register_endpoint=lambda *args: None)
            host.objects["aio_executor"] = SimpleNamespace(
                allocate_executor=lambda _: SimpleNamespace(
                    submit=lambda func, *args, **kwargs: func(*args, **kwargs),
                    wrap_obj=lambda obj: obj))
            stats = load_module(directory, "extras/print_stats.py").load_config(
                host.section(cfg, "printer"))
            host.objects["print_stats"] = stats
            cfg.set("virtual_sdcard", "path", str(native.parent))
            source = virtual_sd_source(tree, directory, self.new)
            expected_name = ("virtual_sdcard_new.py"
                             if self.new and (directory / "extras/aio_executor.py").is_file()
                             else "virtual_sdcard.py")
            self.assertEqual(source.name, expected_name)
            sd = load_module(source.parent, source.name).load_config(
                host.section(cfg, "virtual_sdcard"))
            host.objects["virtual_sdcard"] = sd
            if full_print:
                # Настоящие save_variables/zmod; готовность только zmod,
                # без запуска UART-потока IFS или фоновых задач Flashforge.
                variables = native.with_name("variables.cfg")
                seed_variables(tree, variables, self.save_variables)
                load_persistent_state(m, tree, directory, variables, self.new)
                dispatch._handle_ready()
                host.objects["zmod"]._handle_ready()
                if afc_enabled:
                    mapping.write_text("[1, 2, 3, 4]")
                    afc = afc_module.load_config(host.section(cfg, "zmod_afc"))
                    host.objects["zmod_afc"] = afc
                    afc._ready()
                    self.assertTrue(afc.enabled)
                    check_afc([1, 2, 3, 4], 2)
                    for t, slot in enumerate(assigned):
                        host.execute(f"SET_MAP LANE=lane{slot} MAP=T{t}")
                    check_afc(assigned, 2)
                exclude = load_module(directory, "extras/exclude_object.py").load_config(
                    host.section(cfg, "exclude_object"))
                host.objects["exclude_object"] = exclude
                host.objects["tuning_tower"] = SimpleNamespace(is_active=lambda: False)
                settings = p["configfile"]["settings"]
                settings["virtual_sdcard"] = {"path": str(native.parent) + "/"}
                settings.update({section.lower(): settings.get(section.lower(), {})
                                 for section in cfg.sections() if section.startswith("gcode_macro ")})
                host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
                p["mcu"] = {"mcu_version": "test"}
                client = p["gcode_macro _CLIENT_VARIABLE"]
                model.status["axis_maximum"] = SimpleNamespace(x=client["max_x"], y=client["max_y"], z=220.)
                p["extruder"].update(target=0., temperature=25., can_extrude=False)
                p["heater_bed"].update(target=0., temperature=25.)
            pause = load_module(directory, "extras/pause_resume.py").load_config(
                host.section(cfg, "pause_resume"))
            host.objects["pause_resume"] = pause
            if full_print:
                tenz = TenzModel(m, tree, directory, self.new, clock)
                tenz.feed_weight(150.)
            p["configfile"]["settings"]["pause_resume"] = {
                "recover_velocity": pause.recover_velocity}
            p["configfile"]["settings"]["printer"]["kinematics"] = cfg.get("printer", "kinematics")
            dispatch.get_mutex().test = lambda: False
            dispatch.register_command("SET_IDLE_TIMEOUT", hardware)
            aliases = ("PAUSE", "RESUME", "CANCEL_PRINT", "M24", "M25",
                       "SDCARD_PRINT_FILE", "SDCARD_RESET_FILE", "SET_PRINT_STATS_INFO",
                       "SET_IDLE_TIMEOUT")
            for callback in host.handlers["klippy:connect"]:
                owner = callback.__self__
                if (owner is pause or (full_print and owner is exclude)
                        or getattr(owner, "alias", None) in aliases):
                    callback()
            # Таймер запускается уже после выхода из диспетчера. Поэтому
            # сохраняем регистрацию цепочек на весь жизненный цикл, а не
            # только на время host.execute.
            counts = []
            for section, macro in host.objects.items():
                if section.startswith("gcode_macro ") and hasattr(macro, "template"):
                    def record(context, action=macro.template.run_gcode_from_command, alias=macro.alias):
                        counts.append(alias)
                        action(context)
                        host.chained.add(alias)
                    macro.template.run_gcode_from_command = record
            marks = []
            print_marks = []
        else:
            host.objects["pause_resume"] = SimpleNamespace(
                send_pause_command=lambda: calls.append(("SEND_PAUSE", {})))
        host.execute("G90\nM83\nG92 E7\nG1 F1200")
        before = model.gcode_move.get_status()
        calls.clear()
        uart.clear()
        responses.clear()

        if full_print:
            file = native.with_name("full_print.gcode")
            start = "START_PRINT BED_TEMP=60 EXTRUDER_TEMP=210\n"
            header = ("G90\nM83\nG92 E0\nG1 X100 Y110 Z12 E1 F1200\n"
                      "SET_PRINT_STATS_INFO TOTAL_LAYER=10 CURRENT_LAYER=3\n"
                      "SD_TEST_MARK ID=1\n")
            change = "T1 ; смена прутка\n"
            middle = "SD_TEST_MARK ID=2\nPAUSE\n"
            tail = ("T1\nG1 X101 Y111 Z12 E1 F1200\nSD_TEST_MARK ID=3\n"
                    "END_PRINT\n")
            file.write_text(start + header + change + middle + tail, encoding="utf-8")
            host.execute("M23 full_print.gcode\nSDCARD_SET_CHANNEL CHANNEL=0\n"
                         "SDCARD_ENABLE_FFM ENABLE=1\nM24")
            clock.advance(clock.now)
            self.assertEqual(stats.state, "paused", (stats.error_message, responses[-12:]))
            self.assertTrue(pause.is_paused)
            self.assertEqual([mark[0] for mark in marks], [1, 2])
            self.assertEqual(sd.file_position, len((start + header + change + middle).encode("utf-8")))
            self.assertEqual(print_marks[0], ((100., 110., 12., 1.), 210., 60., True, False))
            for actual, expected in zip(print_marks[1][0], print_marks[0][0]):
                self.assertAlmostEqual(actual, expected)
            self.assertEqual(print_marks[1][1:], print_marks[0][1:])
            self.assertEqual([mark[2] for mark in marks], [2, 4])
            if afc_enabled:
                check_afc(assigned, 4)
            self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 1)
            self.assertIn("_PRINT_CLEAR_NOZZLE", host.chained)
            self.assertIn("_START_PRINT", host.chained)
            self.assertGreaterEqual(tenz.commands.count("H1"), 1)
            self.assertEqual(sum(name == "TEST_AFTER_START" for name, _ in calls), 1)
            loads = sum(cmd.startswith("F10 ") for cmd in uart)
            self.assertGreater(loads, 0)
            if self.scenario.startswith("sd_full_print_afc_cancel_"):
                host.execute("CANCEL_PRINT")
                if stats.state != "cancelled":
                    raise ContractViolation("ifs.afc_cancel", f"После отмены: {stats.state}")
                self.assertIsNone(sd.current_file)
                self.assertFalse(sd.is_active())
                self.assertFalse(pause.is_paused)
                self.assertFalse(sd.change_filament)
                self.assertFalse(sd.enable_ffm)
                self.assertEqual((sd.file_position, sd.file_size), (0, 0))
                self.assertEqual(p["extruder"]["target"], 0.)
                self.assertEqual(p["heater_bed"]["target"], 0.)
                self.assertEqual(tenz.driver.zcontrol, 0)
                expected = [1, 2, 3, 4] if self.save_variables["afc_reset"] else assigned
                check_afc(expected)
                clock.advance(clock.now)
                self.assertEqual([mark[0] for mark in marks], [1, 2])
                self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 1)
                self.assertEqual(sum(cmd.startswith("F10 ") for cmd in uart), loads)
                return
            host.execute("RESUME")
            pos = model.gcode_move.get_status()["gcode_position"]
            for actual, expected in zip(pos, (100., 110., 12., 1.)):
                self.assertAlmostEqual(actual, expected)
            clock.advance(clock.now)
            self.assertEqual([mark[0] for mark in marks], [1, 2, 3])
            self.assertEqual(print_marks[2], ((101., 111., 12., 2.), 210., 60., True, False))
            self.assertEqual(marks[-1][2], 4)
            self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 1)
            self.assertEqual(sum(cmd.startswith("F10 ") for cmd in uart), loads)
            self.assertEqual(stats.state, "complete")
            self.assertEqual(sd.file_position, file.stat().st_size)
            self.assertIsNone(sd.current_file)
            self.assertFalse(pause.is_paused)
            self.assertFalse(sd.change_filament)
            self.assertFalse(sd.enable_ffm)
            self.assertEqual(p["extruder"]["target"], 0.)
            self.assertEqual(p["heater_bed"]["target"], 0.)
            self.assertEqual(host.objects["gcode_macro END_CHANGE_FILAMENT"].variables["last_data"]["channel"], 99)
            self.assertIn("F18", uart)
            self.assertIn("END_PRINT", host.chained)
            self.assertIn("_COMMON_END_PRINT", host.chained)
            self.assertEqual(tenz.driver.zcontrol, 0)
            if afc_enabled:
                expected = [1, 2, 3, 4] if self.save_variables["afc_reset"] else assigned
                check_afc(expected)
            return
        if sd_scenario:
            # Смещения считаются в байтах UTF-8, включая комментарий к T.
            header = "SET_PRINT_STATS_INFO TOTAL_LAYER=10 CURRENT_LAYER=3\nSD_TEST_MARK ID=1\n"
            change = "T1 ; смена прутка\n"
            middle = "SD_TEST_MARK ID=2\n"
            pause_line = "" if unload_stuck else "PAUSE\n"
            tail = "T1\nG1 X101 Y111 Z12 E1 F1200\nSD_TEST_MARK ID=3\n"
            file = native.with_name("ifs_lifecycle.gcode")
            file.write_text(header + change + middle + pause_line + tail, encoding="utf-8")
            host.execute("M23 ifs_lifecycle.gcode\nSDCARD_SET_CHANNEL CHANNEL=0\n"
                         "SDCARD_ENABLE_FFM ENABLE=1\nM24")
            if unload_stuck:
                reason = "Не удалось извлечь пруток из экструдера" if self.lang == "ru" else "Failed to extract filament from extruder"
                with self.assertLogs(level=logging.WARNING) as log:
                    clock.advance(clock.now)
                for record in log.records:
                    self.assertEqual(record.getMessage().strip(), reason)
                self.assertEqual([mark[0] for mark in marks], [1])
                self.assertEqual(sd.file_position, len((header + change).encode("utf-8")))
                self.assertFalse(any(cmd.startswith("F10 ") for cmd in uart))
                self.assertEqual(json.loads(native.read_text())["FFMInfo"]["channel"], 2)
                self.assertNotIn("END_CHANGE_FILAMENT", host.chained)
                self.assertEqual(stats.state, "paused")
                self.assertTrue(pause.is_paused)
                self.assertFalse(sd.is_active())
                # Оператор устранил заклинивание и загрузил требуемую катушку.
                # Выполняем настоящую команду IFS; не меняем канал в SD вручную.
                unload_stuck = False
                host.execute("INSERT_PRUTOK_IFS PRUTOK=4 NEED_STOP=0")
                self.assertTrue(present)
                self.assertEqual(json.loads(native.read_text())["FFMInfo"]["channel"], 4)
                self.assertEqual(sd.get_status(clock.now)["channel"], target)
                self.assertEqual([mark[0] for mark in marks], [1])
                self.assertTrue(pause.is_paused)
            else:
                clock.advance(clock.now)
                self.assertEqual([mark[0] for mark in marks], [1, 2])
                self.assertEqual(sd.file_position,
                                 len((header + change + middle + pause_line).encode("utf-8")))
                for value, expected in zip(marks[-1][1][:3], initial[:3]):
                    self.assertAlmostEqual(value, expected)
                self.assertEqual(marks[-1][2], 4)
                self.assertEqual(stats.state, "paused")
                self.assertTrue(pause.is_paused)
                self.assertFalse(sd.is_active())
            self.assertFalse(sd.change_filament)
            self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 1)
            loads = sum(cmd.startswith("F10 ") for cmd in uart)
            self.assertGreater(loads, 0)
            host.execute("RESUME")
            clock.advance(clock.now)
            self.assertEqual([mark[0] for mark in marks], [1, 2, 3])
            self.assertEqual(marks[-1][1][:3], (101., 111., 12.))
            self.assertEqual(marks[-1][2], 4)
            self.assertEqual(stats.state, "complete")
            self.assertEqual(sd.file_position, file.stat().st_size)
            self.assertIsNone(sd.current_file)
            self.assertFalse(sd.is_active())
            self.assertFalse(pause.is_paused)
            self.assertFalse(sd.change_filament)
            self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 1)
            self.assertEqual(sum(cmd.startswith("F10 ") for cmd in uart), loads)
            return

        command = f"_A_CHANGE_FILAMENT CHANNEL={target} RESTORE_TEMP=1 RESTORE_POSITION=1"
        if self.scenario in ("unload_stuck", "load_missing"):
            # Обработанная ошибка IFS логируется диспетчером на каждом уровне
            # вложенных команд. Не разрешаем посторонние ошибки стенда.
            if self.scenario == "unload_stuck":
                reason = "Не удалось извлечь пруток из экструдера" if self.lang == "ru" else "Failed to extract filament from extruder"
            else:
                reason = f"Нет прутка {spool} в IFS" if self.lang == "ru" else f"No filament {spool} in IFS"
            with self.assertLogs(level=logging.WARNING) as log:
                host.execute(command)
            for record in log.records:
                self.assertEqual(record.getMessage().strip(), reason)
            self.assertTrue(any(reason in response for response in responses))
            self.assertEqual(p["print_stats"]["state"], "paused")
            self.assertIn(("SEND_PAUSE", {}), calls)
            self.assertNotIn("END_CHANGE_FILAMENT", host.chained)
            self.assertEqual(any(cmd.startswith("F10 ") for cmd in uart),
                             self.scenario == "load_missing")
            self.assertFalse(any(cmd.startswith("F23 ") for cmd in uart))
            self.assertIn("F112", uart)
            self.assertIn("F18", uart)
            self.assertEqual(json.loads(native.read_text())["FFMInfo"]["channel"], 2)
            self.assertFalse(any(name == "SDCARD_CLEAR_REFUELLING" for name, _ in calls))
            return

        host.execute(command)
        self.assertIn("END_CHANGE_FILAMENT", host.chained)
        if trash_mode != 2 and "_RESTORE_POSITION_AFTER_FILAMENT_CHANGE" not in host.chained:
            raise ContractViolation("ifs.position", "Не выполнен возврат к позиции печати")
        self.assertEqual(p["print_stats"]["state"], "printing")
        self.assertEqual(json.loads(native.read_text())["FFMInfo"]["channel"], spool)
        self.assertEqual(color.get_status(clock.now)["active_tool_id"], spool - 1)
        self.assertEqual(ifs.get_status(clock.now)["Chan"], spool)
        self.assertTrue(present)
        if self.scenario == "same":
            self.assertEqual(uart, [])
            self.assertNotIn("_INSERT_PRUTOK_IFS", host.chained)
        else:
            self.assertIn("_INSERT_PRUTOK_IFS", host.chained)
            self.assertIn("_IFS_REMOVE_PRUTOK", host.chained)
            self.assertIn("_CUT_PRUTOK", host.chained)
            self.assertEqual("_CLEAR_REZINA" in host.chained,
                             trash_mode == 1 or (trash_mode == 0 and layer == 1))
            self.assertEqual("_FLATTEN_PURGE" in host.chained,
                             trash_mode == 0 and layer > 1)
            self.assertIn("_SBROS_TRASH_DAVIM", host.chained)
            self.assertTrue(any(cmd.startswith("F11 C2 ") for cmd in uart))
            self.assertTrue(any(cmd.startswith(f"F10 C{spool} ") for cmd in uart))
            self.assertIn(f"F23 C{spool}", uart)
        expected_temp = ifs.temp_defaults["PETG"] if trash_mode == 2 else 210.
        if p["extruder"]["target"] != expected_temp:
            raise ContractViolation("ifs.temperature", "Не восстановлена заданная температура")
        self.assertAlmostEqual(p["fan_generic fanM106"]["speed"], .5)
        self.assertTrue(all(sensor["enabled"] for sensor in sensors.values()))
        self.assertEqual(p["toolhead"]["max_accel"], 5000.)
        self.assertEqual(p["toolhead"]["max_velocity"], 300.)
        self.assertEqual(p["toolhead"]["square_corner_velocity"], 5.)
        self.assertEqual(p["gcode_macro _RESTORE_MOTION_LIMITS"]["saved"], 0)
        self.assertEqual(p["gcode_macro END_CHANGE_FILAMENT"]["last_data"],
                         {"restore_position": 0, "restore_temp": 0,
                          "temp": 0, "fan_speed": 0, "channel": 99})
        if sum(name == "SDCARD_CLEAR_REFUELLING" for name, _ in calls) != 1:
            raise ContractViolation("ifs.refuelling", "Флаг смены должен очищаться один раз")
        channels = [int(args["CHANNEL"]) for name, args in calls if name == "SDCARD_SET_CHANNEL"]
        if not channels or any(channel != target for channel in channels):
            raise ContractViolation("ifs.channel", f"Каналы VirtualSD {channels}, ожидался T{target}")
        after = model.gcode_move.get_status()
        if trash_mode == 2:
            # В этом режиме возврат к детали и нагрев задаёт слайсер.
            self.assertNotIn("_RESTORE_POSITION_AFTER_FILAMENT_CHANGE", host.chained)
            self.assertNotIn("_WAIT_TEMP", host.chained)
            self.assertAlmostEqual(model.position[2], initial[2] + 5.)
        else:
            if any(abs(value - expected) > 1e-7
                   for value, expected in zip(model.position[:3], initial[:3])):
                raise ContractViolation("ifs.position", f"Не восстановлена XYZ: {model.position}")
        for key in ("absolute_coordinates", "absolute_extrude", "homing_origin",
                    "speed_factor", "extrude_factor"):
            self.assertEqual(after[key], before[key], key)
        # При раннем возврате без корзины макросы подачи затем выполняют G92 E0.
        # При trash=2 возврат целиком поручен слайсеру. В этих режимах
        # проверяем следующий относительный ход E, а не навязываем E=7.
        if trash_mode == 1 or (trash_mode == 0 and layer == 1):
            self.assertAlmostEqual(after["speed"], before["speed"])
            self.assertAlmostEqual(after["gcode_position"][3], 7.)
        else:
            previous_e = model.position[3]
            host.execute("G1 E1 F300")
            self.assertAlmostEqual(model.position[3], previous_e + 1.)
