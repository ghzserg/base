"""Сквозная печать C5: VirtualSD, смена голов, доки, PAUSE/RESUME."""
import ast
import importlib
import json
import logging
import os
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from dock_motion_model import DockMotionModel
from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_config, mutate_source
from printer_boot import PrinterClock, load_persistent_state, seed_variables
from sd_source import load_virtual_sd, virtual_sd_source


C5_SD_MUTATIONS = (
    Mutation("c5_dock_no_endstop", "искусственная / освобождение защёлки",
             "success", "C5-Pro", False, "gcode_macro STEPPER_UNLOCK",
             "STOP_ON_ENDSTOP=1", "STOP_ON_ENDSTOP=0", "c5.dock_endstop"),
    Mutation("c5_change_no_sensor", "искусственная / датчики после смены",
             "success", "C5-Pro", False, "gcode_macro _B_CHANGE_FILAMENT",
             "_ENABLE_SENSOR", "", "c5.sensors"),
    Mutation("c5_change_wrong_e", "искусственная / восстановление E",
             "success", "C5-Pro", False, "gcode_macro _B_CHANGE_FILAMENT",
             "G92 E{restore_e}", "G92 E0", "c5.extrusion"),
    Mutation("c5_change_no_object", "искусственная / активный объект",
             "success", "C5-Pro", False, "virtual_sdcard.py",
             'self.gcode.run_script_from_command("EXCLUDE_OBJECT_START NAME={}".format(current_object))',
             "pass", "c5.object"),
    Mutation("c5_afc_sd_identity_map", "искусственная / передача карты AFC",
             "full_print_afc_keep", "C5-Pro", False, "virtual_sdcard.py",
             "self.gcode_ex_used_changed[index] = ex",
             "self.gcode_ex_used_changed[index] = self.gcode_ex_used[index]",
             "c5.afc_sd_map"),
    Mutation("c5_afc_sd_ignore_map", "искусственная / выбор физической головы",
             "full_print_afc_keep", "C5-Pro", False, "virtual_sdcard.py",
             "if self.need_check_ex or self.no_filament_check_ex:",
             "if False:", "c5.afc_active"),
    Mutation("c5_afc_no_cancel_reset", "искусственная / отмена после отказа",
             "cancel_after_failure_afc_reset", "C5-Pro", False, "zmod_afc.py",
             "state in ('complete', 'cancelled')",
             "state == 'complete'", "c5.afc_map"),
)


class C5SdLifecycleTest(MatrixCase):
    SCENARIOS = (("success", {}), ("grab_failure", {}),
                 ("cancel_after_failure", {}), ("grab_failure_object", {}),
                 ("full_print", {"disable_priming": 1, "mesh_test": 0,
                                 "force_md5": 0, "clear": "_CLEAR1",
                                 "remove_filament": 0}),
                 ("full_print_afc_keep", {"disable_priming": 1, "mesh_test": 0,
                                          "force_md5": 0, "clear": "_CLEAR1",
                                          "remove_filament": 0, "afc": 1, "afc_reset": 0}),
                 ("full_print_afc_reset", {"disable_priming": 1, "mesh_test": 0,
                                           "force_md5": 0, "clear": "_CLEAR1",
                                           "remove_filament": 0, "afc": 1, "afc_reset": 1}),
                 ("cancel_after_failure_afc_keep", {"afc": 1, "afc_reset": 0}),
                 ("cancel_after_failure_afc_reset", {"afc": 1, "afc_reset": 1}))

    def runTest(self, mutation=None):
        if self.profile.repo != "z_c5pro" or self.screen:
            self.skipTest("Доки управляются Z-Mod на C5/C5 Pro без родного экрана")
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        if mutation is None or mutation.section in ("virtual_sdcard.py", "zmod_afc.py"):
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
        module_path = DEPS / "z_c5pro/.shell" if self.new else directory / "extras"
        for name in ("zmod_color.py", "zmod_afc.py"):
            self.assertEqual((module_path / name).read_bytes(),
                             (DEPS / "z_c5pro/.shell" / name).read_bytes())
        package = ModuleType("test_c5_sd_extras")
        package.__path__ = [str(module_path)]
        sys.modules[package.__name__] = package
        try:
            module = importlib.import_module(package.__name__ + ".zmod_color")
            with tempfile.TemporaryDirectory(dir=self.context.work) as path:
                work = Path(path)
                if mutation and mutation.section == "zmod_afc.py":
                    source = module_path / mutation.section
                    (work / source.name).write_text(mutate_source(source.read_text(), mutation))
                    package.__path__.insert(0, str(work))
                afc_module = importlib.import_module(package.__name__ + ".zmod_afc")
                (work / "general.json").write_text(json.dumps({"serialNumber": "TEST"}))
                (work / "network.json").write_text(json.dumps({"lanModeCode": "TEST"}))
                (work / "filament.json").write_text("{}")
                with patch.multiple(module, FFCONFIG=str(work) + "/",
                                    TYPECONFIG=str(work / "materials.json"),
                                    FILE_CONFIG=str(work / "file.json")), \
                        patch.object(afc_module, "FILE_CONFIG", str(work / "file.json")):
                    self.check_lifecycle(m, tree, directory, module, work, mutation, afc_module)
        finally:
            for name in tuple(sys.modules):
                if name == package.__name__ or name.startswith(package.__name__ + "."):
                    sys.modules.pop(name, None)

    def check_lifecycle(self, m, tree, directory, module, work, mutation, afc_module):
        host, cfg, p = m.host, m.config, m.printer
        dispatch = host.dispatch
        full_print = self.scenario.startswith("full_print")
        afc_enabled = "_afc_" in self.scenario
        cancel_after_failure = self.scenario.startswith("cancel_after_failure")
        assigned = [1, 3, 2, 4]
        mapping = work / "file.json"
        clock = PrinterClock()
        clock.bind(host.reactor)
        docks = [(290., y) for y in (40., 100., 160., 220.)]
        calibration = {"z_station_pos": -1.78}
        for tool, (x, y) in enumerate(docks):
            suffix = "" if tool == 0 else str(tool)
            calibration.update({f"x_check_pos{suffix}": x, f"y_check_pos{suffix}": y,
                                f"t{tool}_offset_x": 0., f"t{tool}_offset_y": 0.,
                                f"t{tool}_offset_z": -1.78})
        (work / "extruder.json").write_text(json.dumps(calibration))
        (work / "zoffset.json").write_text(json.dumps(
            {f"z_offset_t{tool + 1}": 0. for tool in range(4)}))
        model = DockMotionModel(m, directory, docks)
        move = model.gcode_move
        p["toolhead"].update(max_velocity=300., max_accel=5000., square_corner_velocity=5.)
        p["heater_bed"] = {"target": 60., "temperature": 60.}
        p["idle_timeout"] = {"state": "Printing"}
        p["fan_generic fanM106"] = {"speed": .5}
        settings = p["configfile"]["settings"]
        settings["idle_timeout"] = {"timeout": cfg.getfloat("idle_timeout", "timeout")}
        settings["printer"]["kinematics"] = cfg.get("printer", "kinematics")
        sensors = {}
        for tool in range(4):
            heater = "extruder" if tool == 0 else f"extruder{tool}"
            p[heater] = {"target": 210., "temperature": 210., "can_extrude": True}
            for prefix, section in (("fd", "filament_switch_sensor"),
                                    ("fm", "filament_motion_sensor")):
                name = f"{prefix}_ex{tool}"
                sensors[name] = {"enabled": tool == 0, "filament_detected": True}
                p[f"{section} {name}"] = sensors[name]
        host.objects["save_variables"] = SimpleNamespace(
            allVariables=m.variables, get_status=lambda _: {"variables": m.variables})
        host.objects["webhooks"] = SimpleNamespace(register_endpoint=lambda *args: None)
        host.is_shutdown = lambda: False
        color = module.load_config(host.section(cfg, "zmod_color"))
        host.objects["zmod_color"] = color
        color.lang = self.lang
        if afc_enabled:
            color.orca_lanes = False
        color.toolhead = model
        color.gcode_move = move
        color.macro_obj = None
        color.COLOR_MAPPING = {"ffffff": "White"}
        color.fd_sensors = [host.lookup_object(f"filament_switch_sensor fd_ex{i}")
                            for i in range(4)]
        color.home_objs = [SimpleNamespace(get_status=lambda _, i=i: {"state": model.home[i]})
                           for i in range(4)]
        color.grab_objs = [SimpleNamespace(get_status=lambda _, i=i: {"state": model.grab[i]})
                           for i in range(4)]
        color.retry = 2
        if full_print:
            for i in range(4):
                host.objects[f"gcode_button extruder_pos{i + 1}"] = color.home_objs[i]
                host.objects[f"gcode_button extruder_grab{i + 1}"] = color.grab_objs[i]
            for name in ("frontDoor", "topDoor"):
                section = "gcode_button " + name
                if cfg.has_section(section):
                    p[section] = {"state": "PRESSED"}

        stats = load_module(directory, "extras/print_stats.py").load_config(
            host.section(cfg, "printer"))
        host.objects["print_stats"] = stats
        cfg.set("virtual_sdcard", "path", str(work))
        # Прогрев следующих голов проверяется отдельно: в этом сценарии
        # тестируем смену, байтовое смещение и восстановление после ошибки.
        cfg.set("virtual_sdcard", "enable_preheat", "False")
        source = virtual_sd_source(tree, directory, self.new)
        if mutation and mutation.section == "virtual_sdcard.py":
            changed = work / source.name
            changed.write_text(mutate_source(source.read_text(), mutation))
            source = changed
        sd = load_virtual_sd(source, tree, self.context.work).load_config(
            host.section(cfg, "virtual_sdcard"))
        host.objects["virtual_sdcard"] = sd
        if full_print or afc_enabled:
            variables = work / "variables.cfg"
            seed_variables(tree, variables, self.save_variables)
            load_persistent_state(m, tree, directory, variables, self.new)
            dispatch._handle_ready()
            host.objects["zmod"]._handle_ready()
            settings["virtual_sdcard"] = {"path": str(work) + "/"}
            settings.update({section.lower(): settings.get(section.lower(), {})
                             for section in cfg.sections() if section.startswith("gcode_macro ")})
            host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
            p["mcu"] = {"mcu_version": "test"}
        # VirtualSD временно завершает активный объект перед сменой головы.
        # Используем реальный модуль установленного Klipper, включая reset_file.
        exclude = load_module(directory, "extras/exclude_object.py").load_config(
            host.section(cfg, "exclude_object"))
        host.objects["exclude_object"] = exclude
        host.objects["tuning_tower"] = SimpleNamespace(is_active=lambda: False)
        pause = load_module(directory, "extras/pause_resume.py").load_config(
            host.section(cfg, "pause_resume"))
        host.objects["pause_resume"] = pause
        settings["pause_resume"] = {"recover_velocity": pause.recover_velocity}
        dispatch.get_mutex().test = lambda: False

        marks, responses, counts = [], [], []
        heat_marks = []
        afc_active_errors = []
        motor_pins = {}
        release_endstops = []
        heaters = ["heater_bed", "extruder", "extruder1", "extruder2", "extruder3"]
        dispatch.register_output_handler(responses.append)

        def check_afc(expected, active, defer_active=False):
            clock.pause(clock.now + 1.)
            status = host.objects["AFC"].get_status(clock.now)
            if json.loads(mapping.read_text()) != expected:
                raise ContractViolation("c5.afc_map", f"Неверная карта AFC: {mapping.read_text()}")
            for i in range(1, 5):
                lane = host.objects[f"AFC_lane lane{i}"].get_status(clock.now)
                self.assertEqual(lane["map"], [f"T{t}" for t, slot in enumerate(expected) if slot == i])
                if lane["tool_loaded"] != (i == active):
                    afc_active_errors.append(f"lane{i}: tool_loaded={lane['tool_loaded']}, ожидалась lane{active}")
            if active and status["current_lane"] != f"lane{active}":
                afc_active_errors.append(f"current_lane={status['current_lane']}, ожидалась lane{active}")
            if afc_active_errors and not defer_active:
                raise ContractViolation("c5.afc_active", "; ".join(afc_active_errors))

        def hardware(gcmd):
            name = gcmd.get_command()
            args = gcmd.get_command_parameters()
            if name == "SET_PIN":
                pin = gcmd.get("PIN")
                self.assertIn(pin, ("A4988_REF", "enable_gear_stepper"))
                motor_pins[pin] = gcmd.get_float("VALUE", minval=0., maxval=1.)
            elif name == "MANUAL_STEPPER":
                # MOTOR_GRAB/RELEASE и STEPPER_LOCK/UNLOCK исполняются
                # из printer.motor.cfg. Механика меняет датчики только
                # при команде реальному gear_stepper.
                self.assertEqual(gcmd.get("STEPPER"), "gear_stepper")
                self.assertEqual(gcmd.get_int("ENABLE"), 1)
                self.assertEqual(gcmd.get_float("SET_POSITION"), 0.)
                distance = gcmd.get_float("MOVE")
                if distance < 0:
                    release_endstops.append(gcmd.get_int("STOP_ON_ENDSTOP", 0))
                    self.assertAlmostEqual(motor_pins["A4988_REF"], .35)
                    action = "MOTOR_RELEASE"
                elif distance == .07:
                    self.assertAlmostEqual(motor_pins["A4988_REF"], .25)
                    action = "MOTOR_GRAB"
                else:
                    self.assertAlmostEqual(distance, .03)
                    self.assertAlmostEqual(motor_pins["A4988_REF"], .25)
                    action = "MOTOR_GRAB2"
                model.motor(SimpleNamespace(get_command=lambda: action))
                tool = model.latched
                model.status["extruder"] = ("" if tool is None else
                                           "extruder" if tool == 0 else f"extruder{tool}")
            elif name in ("M104", "M104.1"):
                tool = gcmd.get_int("T", 0)
                heater = p["extruder" if tool == 0 else f"extruder{tool}"]
                temp = gcmd.get_float("S")
                heater.update(target=temp, temperature=temp, can_extrude=temp >= 170)
            elif name == "SET_HEATER_TEMPERATURE":
                temp = gcmd.get_float("TARGET")
                p[gcmd.get("HEATER")].update(
                    target=temp, temperature=temp, can_extrude=temp >= 170)
            elif name == "M140":
                temp = gcmd.get_float("S")
                p["heater_bed"].update(target=temp, temperature=temp)
            elif name == "TEMPERATURE_WAIT":
                temp = p[gcmd.get("SENSOR")]["temperature"]
                self.assertGreaterEqual(temp, gcmd.get_float("MINIMUM"))
                self.assertLessEqual(temp, gcmd.get_float("MAXIMUM", float("inf")))
            elif name == "_SET_FAN_SPEED":
                p.setdefault("fan_generic " + gcmd.get("FAN"), {})["speed"] = gcmd.get_float("SPEED")
            elif name == "TURN_OFF_HEATERS":
                for heater in heaters:
                    p[heater].update(target=0., temperature=0., can_extrude=False)
            elif name == "SAVE_VARIABLE":
                m.variables[gcmd.get("VARIABLE")] = ast.literal_eval(gcmd.get("VALUE"))
            elif name in ("M106", "M107"):
                p["fan_generic fanM106"]["speed"] = (gcmd.get_float("S", 0.) / 255.
                                                     if name == "M106" else 0.)
            elif name == "_SET_FILAMENT_SENSOR":
                sensors[gcmd.get("SENSOR")]["enabled"] = bool(gcmd.get_int("ENABLE"))
            elif name == "SET_VELOCITY_LIMIT":
                for arg, key in (("VELOCITY", "max_velocity"), ("ACCEL", "max_accel"),
                                 ("SQUARE_CORNER_VELOCITY", "square_corner_velocity")):
                    if arg in args:
                        p["toolhead"][key] = gcmd.get_float(arg)
            elif name == "SD_TEST_MARK":
                self.assertTrue(sd.cmd_from_sd)
                marks.append((gcmd.get_int("ID"), tuple(move.get_status()["gcode_position"]),
                              color.get_status(clock.now)["active_tool_id"], sd.file_position,
                              exclude.get_status(clock.now)["current_object"]))
                if full_print:
                    self.assertEqual(stats.state, "printing")
                    heat_marks.append(tuple(p[name]["target"] for name in heaters))
                if afc_enabled:
                    active = {1: 1, 2: 2, 3: 2, 4: 2, 5: 3, 6: 1}[gcmd.get_int("ID")]
                    check_afc(assigned if gcmd.get_int("ID") != 6 or not self.save_variables["afc_reset"]
                              else [1, 2, 3, 4], active, defer_active=True)

        for name in ("SET_PIN", "MANUAL_STEPPER",
                     "RESPOND", "M400", "M104", "M140", "SET_HEATER_TEMPERATURE",
                     "TEMPERATURE_WAIT", "_SET_FILAMENT_SENSOR", "RESET_FILAMENT_SENSOR",
                     "SET_VELOCITY_LIMIT", "SET_FAN_SPEED", "SET_IDLE_TIMEOUT",
                     "UPDATE_DELAYED_GCODE", "SD_TEST_MARK", "TURN_OFF_HEATERS",
                     "SAVE_VARIABLE", "RUN_SHELL_COMMAND", "_ZMOD_CANCEL_PREPARED",
                     "SET_SKEW", "ZCONTROL_OFF", "M106", "M107",
                     "SET_INPUT_SHAPER", "TEST_AFTER_START") + (
                         ("SET_PA_ADVANCE", "SET_FAN_M106P2", "SET_FAN_M106") if afc_enabled else ()):
            if name not in dispatch.ready_gcode_handlers:
                dispatch.register_command(name, hardware)
        aliases = ("PAUSE", "RESUME", "CANCEL_PRINT", "M24", "M25",
                   "SDCARD_PRINT_FILE", "SDCARD_RESET_FILE", "SET_PRINT_STATS_INFO",
                   "SET_IDLE_TIMEOUT", "SET_FAN_SPEED", "M104")
        for callback in host.handlers["klippy:connect"]:
            if (callback.__self__ in (pause, exclude)
                    or getattr(callback.__self__, "alias", None) in aliases):
                callback()
        for section, macro in host.objects.items():
            if section.startswith("gcode_macro ") and hasattr(macro, "template"):
                def record(context, action=macro.template.run_gcode_from_command, alias=macro.alias):
                    counts.append(alias)
                    action(context)
                    host.chained.add(alias)
                macro.template.run_gcode_from_command = record

        if full_print:
            # Настоящая инициализация color на готовом конфиге. Фоновая
            # публикация в Moonraker не запускается в тестовом процессе.
            with patch.object(module.threading.Thread, "start", return_value=None):
                color._handle_ready()

        restore_path = os.environ.get("ZMOD_RESTORE_SCRIPT")
        if (restore_path and os.environ.get("ZMOD_RESTORE_FAMILY") == "c5pro"
                and self.new and self.scenario == "success"):
            # Исполняем команды из C-генератора на настоящих доках и VirtualSD.
            lines = Path(restore_path).read_text().splitlines()
            prepare = next(line for line in lines if line.startswith("_PREPARE_RESTORE_TEMP"))
            select = next(line for line in lines if line.startswith("M23 "))
            seek = next(line for line in lines if line.startswith("M26 "))
            resume = next(line for line in lines if line == "M24")
            file = work / "test.gcode"
            file.write_text(";x\nSD_TEST_MARK ID=1\nG90\nG1 X10 Y20 Z30 F600\nSD_TEST_MARK ID=2\n")
            # G28 XY — граница homing MCU; парковку выполняет реальный _T_OUT.
            def home_xy(gcmd):
                if model.latched is not None:
                    dispatch.run_script_from_command("_T_OUT")
                model.status["homed_axes"] = "xyz"
            dispatch.ready_gcode_handlers["G28"] = home_xy
            host.execute("G90\nG1 Z51 F600")
            host.execute(prepare)
            self.assertEqual(model.latched, 2)
            self.assertEqual(color.get_status(clock.now)["active_tool_id"], 2)
            host.execute(select + "\n" + seek)
            self.assertEqual(sd.file_position, 3)
            host.execute(resume)
            clock.advance(clock.now)
            self.assertEqual([mark[0] for mark in marks], [1, 2])
            self.assertEqual(marks[0][3], 3)
            self.assertEqual(marks[-1][1][:3], (10., 20., 30.))
            self.assertEqual(marks[-1][2], 2)
            self.assertEqual(sd.file_position, file.stat().st_size)
            self.assertEqual(stats.state, "complete")
            return

        # Смена начинается не с подложного active_tool_id, а с реального
        # захвата T0. Сигналы восьми датчиков зависят от модели доков.
        host.execute("_T_IN T=0\nG90\nM83\nG1 X130 Y130 Z12 F1200\nG92 E7")
        self.assertEqual(color.get_status(clock.now)["active_tool_id"], 0)
        self.assertEqual(model.events, [("grab", 0)])
        failed_grab = self.scenario != "success" and not full_print
        has_object = full_print or cancel_after_failure or self.scenario in ("success", "grab_failure_object")
        if afc_enabled:
            afc = afc_module.load_config(host.section(cfg, "zmod_afc"))
            host.objects["zmod_afc"] = afc
            afc._ready()
            self.assertTrue(afc.enabled)
            check_afc([1, 2, 3, 4], 1)
            host.execute("SET_MAP LANE=lane3 MAP=T1\nSET_MAP LANE=lane2 MAP=T2")
            check_afc(assigned, 1)
        if failed_grab:
            model.fail_grab = color.retry
        header = "SET_PRINT_STATS_INFO TOTAL_LAYER=10 CURRENT_LAYER=3\nSD_TEST_MARK ID=1\n"
        if has_object:
            header = "EXCLUDE_OBJECT_START NAME=PART\n" + header
        if full_print:
            # Голову T0 выбирает подготовка файла; сам START_PRINT выполняется
            # из VirtualSD. Остальные головы нагреваются командами слайсера.
            for heater in heaters:
                p[heater].update(target=0., temperature=25., can_extrude=False)
            header = ("START_PRINT BED_TEMP=60 EXTRUDER_TEMP=210\n"
                      "SET_HEATER_TEMPERATURE HEATER=extruder1 TARGET=215\n"
                      "SET_HEATER_TEMPERATURE HEATER=extruder2 TARGET=220\n"
                      "G90\nM83\nG92 E6\nG1 X130 Y130 Z12 E1 F1200\n" + header)
        first_tool, last_tool = ("T2", "T1") if afc_enabled else ("T1", "T2")
        change = f"{first_tool} ; смена головы\n"
        after_change = "SD_TEST_MARK ID=2\nG1 X130 Y130 Z12 F1200\nSD_TEST_MARK ID=3\n"
        pause_line = "" if failed_grab else "PAUSE\n"
        tail = (f"{first_tool}\nG1 E1 F300\nSD_TEST_MARK ID=4\n"
                f"{last_tool}\nG1 X130 Y130 Z12 F1200\nSD_TEST_MARK ID=5\n")
        if full_print:
            tail += "EXCLUDE_OBJECT_END NAME=PART\nEND_PRINT\n"
        file = work / "c5.gcode"
        file.write_text(header + change + after_change + pause_line + tail, encoding="utf-8")
        host.execute("M23 c5.gcode\nSDCARD_SET_CHANNEL CHANNEL=0\nSDCARD_ENABLE_FFM ENABLE=1")
        if afc_enabled:
            # Передаём карту в VirtualSD настоящей командой подготовки C5.
            host.execute("_T_PREPARE_RESTORE")
            if (sd.gcode_ex_used_changed[:4] != ["T0", "T2", "T1", "T3"]
                    or not sd.need_check_ex):
                raise ContractViolation("c5.afc_sd_map",
                                        f"Карта VirtualSD: {sd.gcode_ex_used_changed[:4]}, need_check_ex={sd.need_check_ex}")
        host.execute("M24")
        if failed_grab:
            reason = "Ошибка T_IN после" if self.lang == "ru" else "T_IN Error after"
            with self.assertLogs(level=logging.WARNING) as log:
                clock.advance(clock.now)
            for record in log.records:
                self.assertIn(reason, record.getMessage())
            self.assertTrue(any(reason in response for response in responses))
            self.assertEqual([mark[0] for mark in marks], [1])
            self.assertEqual(sd.file_position, len(header.encode("utf-8")))
            self.assertEqual(color.get_status(clock.now)["active_tool_id"], -1)
            self.assertEqual(host.objects["gcode_macro _B_CHANGE_FILAMENT"].variables["t"], 1)
            self.assertEqual(model.events, [("grab", 0), ("release", 0),
                                            ("grab", 1), ("release", 1),
                                            ("grab", 1), ("release", 1)])
            self.assertTrue(sd.change_filament)
        else:
            clock.advance(clock.now)
            # Не выбрасываем исключение из G-code callback: это shutdown Klipper.
            if afc_active_errors:
                raise ContractViolation("c5.afc_active", "; ".join(afc_active_errors))
            self.assertEqual(stats.state, "paused", (stats.error_message, responses[-12:]))
            self.assertEqual([mark[0] for mark in marks], [1, 2, 3], responses[-18:])
            self.assertAlmostEqual(marks[1][1][2], 17.)
            self.assertEqual(marks[1][2], 1)
            if [mark[4] for mark in marks] != ["PART"] * 3:
                raise ContractViolation("c5.object", "Потерян активный объект после успешной смены")
            if abs(marks[1][1][3] - marks[0][1][3]) > 1e-7:
                raise ContractViolation("c5.extrusion", "Не восстановлена координата E после смены")
            self.assertEqual(marks[2][1][:3], (130., 130., 12.))
            self.assertEqual(sd.file_position, len((header + change + after_change + pause_line).encode("utf-8")))
            self.assertFalse(sd.change_filament)
        if has_object and failed_grab:
            self.assertIsNone(exclude.get_status(clock.now)["current_object"])
            self.assertEqual(sd.toolchange_object, "PART")
        self.assertEqual(stats.state, "paused")
        self.assertTrue(pause.is_paused)
        self.assertFalse(sd.is_active())
        if not release_endstops or any(value != 1 for value in release_endstops):
            raise ContractViolation("c5.dock_endstop", "Освобождение защёлки без STOP_ON_ENDSTOP=1")

        if afc_enabled:
            check_afc(assigned, 0 if failed_grab else 2)
        if cancel_after_failure:
            # Отменяем уже приостановленную смену, не искусственно
            # прерываем выполняющийся макрос из того же потока.
            host.execute("CANCEL_PRINT")
            self.assertEqual(stats.state, "cancelled")
            self.assertIsNone(sd.current_file)
            self.assertFalse(sd.is_active())
            self.assertFalse(sd.change_filament)
            self.assertFalse(pause.is_paused)
            self.assertEqual((sd.file_position, sd.file_size), (0, 0))
            self.assertEqual(host.objects["gcode_macro _B_CHANGE_FILAMENT"].variables["t"], -1)
            self.assertTrue(all(p[name]["target"] == 0. for name in heaters))
            self.assertIsNone(model.latched)
            self.assertEqual(model.home, ["PRESSED"] * 4)
            self.assertEqual(model.grab, ["RELEASED"] * 4)
            self.assertEqual([mark[0] for mark in marks], [1])
            if afc_enabled:
                expected = [1, 2, 3, 4] if self.save_variables["afc_reset"] else assigned
                check_afc(expected, 0)
            events = list(model.events)
            clock.advance(clock.now)
            self.assertEqual(model.events, events)
            self.assertEqual([mark[0] for mark in marks], [1])
            # Подготовка следующей печати (START_PRINT отдельно).
            host.execute("_T_IN T=0")
            next_file = work / "next.gcode"
            # Повторный T0 с уже выбранным каналом не должен оживить PART.
            next_file.write_text("T0\nSD_TEST_MARK ID=6\n", encoding="utf-8")
            host.execute("M23 next.gcode\nSDCARD_SET_CHANNEL CHANNEL=0\nM24")
            clock.advance(clock.now)
            if afc_active_errors:
                raise ContractViolation("c5.afc_active", "; ".join(afc_active_errors))
            self.assertEqual([mark[0] for mark in marks], [1, 6])
            self.assertEqual(marks[-1][2], 0)
            self.assertIsNone(marks[-1][4])
            self.assertIsNone(sd.toolchange_object)
            self.assertEqual(stats.state, "complete")
            self.assertEqual(sd.file_position, next_file.stat().st_size)
            self.assertFalse(sd.change_filament)
            return

        # При отказе _B_CHANGE_FILAMENT выполняется из RESUME, а T1
        # перечитывается из файла уже с правильным load_channel.
        host.execute("RESUME")
        clock.advance(clock.now)
        if afc_active_errors:
            raise ContractViolation("c5.afc_active", "; ".join(afc_active_errors))
        self.assertEqual([mark[0] for mark in marks], [1, 2, 3, 4, 5])
        self.assertEqual(marks[2][1][:3], (130., 130., 12.))
        self.assertEqual(marks[3][2], 1)
        self.assertEqual(marks[-1][1][:3], (130., 130., 12.))
        self.assertEqual(marks[-1][2], 2)
        if full_print:
            self.assertEqual([mark[4] for mark in marks], ["PART"] * 5)
            self.assertEqual(heat_marks[0], (60., 210., 215., 220., 0.))
            self.assertEqual(heat_marks[3][2], 215.)
            self.assertEqual(heat_marks[4][3], 220.)
            self.assertAlmostEqual(marks[0][1][3], 7.)
            self.assertAlmostEqual(marks[3][1][3], 8.)
            self.assertAlmostEqual(marks[4][1][3], 8.)
            self.assertEqual(stats.state, "complete", (stats.error_message, responses[-12:]))
            self.assertIsNone(sd.current_file)
            self.assertEqual(sd.file_position, file.stat().st_size)
            self.assertFalse(pause.is_paused)
            self.assertFalse(sd.change_filament)
            self.assertIsNone(sd.toolchange_object)
            self.assertIsNone(model.latched)
            self.assertEqual(color.get_status(clock.now)["active_tool_id"], -1)
            self.assertEqual(model.home, ["PRESSED"] * 4)
            self.assertEqual(model.grab, ["RELEASED"] * 4)
            self.assertTrue(all(p[name]["target"] == 0. for name in heaters))
            self.assertIsNone(exclude.get_status(clock.now)["current_object"])
            self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 2)
            self.assertEqual(model.events, [("grab", 0), ("release", 0), ("grab", 1),
                                            ("release", 1), ("grab", 2), ("release", 2)])
            self.assertEqual(host.objects["gcode_macro _B_CHANGE_FILAMENT"].variables["t"], -1)
            self.assertIn("_START_PRINT", host.chained)
            self.assertIn("END_PRINT", host.chained)
            self.assertIn("_COMMON_END_PRINT", host.chained)
            if afc_enabled:
                expected = [1, 2, 3, 4] if self.save_variables["afc_reset"] else assigned
                check_afc(expected, 0)
            return
        if self.scenario == "success":
            self.assertEqual([mark[4] for mark in marks], ["PART"] * 5)
        self.assertEqual(color.get_status(clock.now)["active_tool_id"], 2)
        self.assertEqual(model.latched, 2)
        self.assertEqual(model.home.count("RELEASED"), 1)
        self.assertEqual(model.grab.count("PRESSED"), 1)
        self.assertEqual(sd.load_channel, 2)
        self.assertIsNone(sd.toolchange_object)
        self.assertFalse(sd.change_filament)
        self.assertFalse(pause.is_paused)
        self.assertEqual(stats.state, "complete")
        self.assertIsNone(sd.current_file)
        self.assertEqual(sd.file_position, file.stat().st_size)
        self.assertEqual(host.objects["gcode_macro _B_CHANGE_FILAMENT"].variables["t"], -1)
        self.assertEqual(counts.count("_A_CHANGE_FILAMENT"), 2)
        enabled = [name for name, state in sensors.items() if state["enabled"]]
        if enabled != ["fd_ex2", "fm_ex2"]:
            raise ContractViolation("c5.sensors", f"После смены активны датчики {enabled}")
        expected = [("grab", 0), ("release", 0)]
        if failed_grab:
            expected += [("grab", 1), ("release", 1)] * color.retry
        expected += [("grab", 1), ("release", 1), ("grab", 2)]
        self.assertEqual(model.events, expected)
        if self.scenario == "grab_failure_object":
            if [mark[4] for mark in marks] != ["PART"] * 5:
                raise ContractViolation("c5.object_after_failure",
                                        f"После отказа потерян объект: {[mark[4] for mark in marks]}")
