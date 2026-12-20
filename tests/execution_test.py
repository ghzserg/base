"""Вложенные макросы и переходы состояния через диспетчер Klipper."""
import importlib
import hashlib
import json
import logging
import os
import time
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, mutate_source
from motion_model import MotionModel
from printer_boot import boot_printer, load_persistent_state, seed_variables
from sd_source import load_virtual_sd, virtual_sd_source
from sd_feature_test import check_sd_feature


class ExecutionTest(MatrixCase):
    SCENARIOS = (("default", {}), ("sd_lifecycle", {"disable_priming": 1, "mesh_test": 0,
                                                  "clear": "_CLEAR1", "force_md5": 0}),
                 ("sd_ifs", {"use_trash_on_print": 2}), ("sd_control", {}),
                 ("sd_feature", {}),
                 ("cancel_lifecycle", {}),
                 ("md5_lifecycle", {"force_md5": 1, "disable_priming": 1, "mesh_test": 0}),
                 ("sd_motion_lifecycle", {"disable_priming": 1, "mesh_test": 0,
                                          "clear": "_CLEAR1", "force_md5": 0,
                                          "load_zoffset": 0}),
                 ("sd_prime_lifecycle", {"disable_priming": 0, "mesh_test": 0,
                                         "clear": "_CLEAR1", "force_md5": 0,
                                         "load_zoffset": 0}))

    def runTest(self, mutation=None):
        if self.scenario == "cancel_lifecycle" and not self.new:
            self.skipTest("CANCEL проверяется на новом Klipper")
        if self.scenario == "sd_control" and self.screen:
            self.skipTest("Управление печатью с родным экраном зависит от внешнего процесса Flashforge")
        if self.scenario == "sd_lifecycle" and (self.profile.repo != "z_ff5m" or self.screen):
            self.skipTest("Цикл чтения SD проверяется на AD5M/Pro без родного экрана")
        if self.scenario in ("sd_motion_lifecycle", "sd_prime_lifecycle") and (
                self.profile.repo != "z_ff5m" or self.screen):
            self.skipTest("Полный цикл с настоящим gcode_move на AD5M/Pro без экрана")
        if self.scenario == "sd_ifs" and (self.profile.repo != "z_ad5x" or self.screen or self.new):
            self.skipTest("Перехват T-команд в VirtualSD проверяется на родном Klipper AD5X без экрана")
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        if self.scenario == "sd_feature":
            source = virtual_sd_source(tree, directory, self.new)
            with tempfile.TemporaryDirectory(dir=self.context.work) as path:
                if mutation:
                    changed = Path(path) / source.name
                    changed.write_text(mutate_source(source.read_text(), mutation))
                    source = changed
                module = load_virtual_sd(source, tree, self.context.work)
                try:
                    check_sd_feature(self, module)
                except AssertionError as error:
                    raise ContractViolation("sd.feature", str(error)) from error
            return
        m = self.macros()
        cfg, screen = m.config, self.screen
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            variables_file = Path(path) / "variables.cfg"
            seed_variables(tree, variables_file, self.save_variables)
            self.check_execution(m, cfg, tree, directory, screen, variables_file, mutation)

    def check_execution(self, m, cfg, tree, directory, screen, variables_file, mutation):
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
        zmod_module = load_persistent_state(m, tree, directory, variables_file, self.new)
        pause_source = directory / "extras/pause_resume.py"
        if mutation and mutation.section == "pause_resume.py":
            changed = variables_file.with_name("pause_resume.py")
            changed.write_text(mutate_source(pause_source.read_text(), mutation))
            pause_source = changed
        pause_module = load_module(pause_source.parent, pause_source.name)
        pause = pause_module.load_config(host.section(cfg, "pause_resume"))
        host.objects["pause_resume"] = pause
        mod_dir = DEPS / tree.profile.repo / ".shell" if self.new else directory / "extras"
        p["print_stats"].update(state="standby", info={"current_layer": 1})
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
        for section in cfg.sections():
            if section.startswith(("filament_motion_sensor ", "filament_switch_sensor ",
                                   "zmod_ifs_motion_sensor ", "zmod_ifs_switch_sensor ")):
                name = section.replace("zmod_ifs_", "filament_", 1)
                p[name] = {"enabled": True, "filament_detected": True}
        fail_bed_wait = False
        marks = []
        motion_lifecycle = self.scenario in ("sd_motion_lifecycle", "sd_prime_lifecycle")
        model = MotionModel(m, directory, (20., 30., 5., 0.)) if motion_lifecycle else None
        print_marks = []
        if model is not None:
            heaters.update(heater_bed=0., extruder=0.)
            p["heater_bed"].update(target=0., temperature=25.)
            p["extruder"].update(target=0., temperature=25., can_extrude=False)

        def set_target(heater, target):
            heaters[heater] = target
            if model is not None and heater in p:
                p[heater].update(target=target, temperature=target if target else 25.)
                if heater.startswith("extruder"):
                    p[heater]["can_extrude"] = target >= 170.

        def hardware(gcmd):
            name = gcmd.get_command()
            args = gcmd.get_command_parameters()
            calls.append((name, args, gcmd.get_raw_command_parameters()))
            if name == "SET_HEATER_TEMPERATURE":
                set_target(gcmd.get("HEATER"), gcmd.get_float("TARGET"))
            elif name == "M140":
                set_target("heater_bed", gcmd.get_float("S"))
            elif model is not None and name == "M104":
                set_target("extruder", gcmd.get_float("S"))
            elif model is not None and name == "_SET_FAN_SPEED":
                p.setdefault("fan_generic " + gcmd.get("FAN"), {})["speed"] = gcmd.get_float("SPEED")
            elif model is not None and name == "SET_VELOCITY_LIMIT":
                for arg, key in (("VELOCITY", "max_velocity"), ("ACCEL", "max_accel"),
                                 ("SQUARE_CORNER_VELOCITY", "square_corner_velocity")):
                    if arg in args:
                        p["toolhead"][key] = gcmd.get_float(arg)
            elif name == "G1":
                pos = p["gcode_move"]["gcode_position"]
                for axis in ("x", "y", "z"):
                    if axis.upper() in args:
                        pos[axis] = float(args[axis.upper()])
            elif name == "SD_TEST_MARK":
                marks.append(gcmd.get_int("ID"))
                if model is not None:
                    self.assertTrue(sd.cmd_from_sd)
                    self.assertEqual(stats.state, "printing")
                    status = model.gcode_move.get_status()
                    print_marks.append((tuple(status["gcode_position"]), dict(heaters),
                                        status["absolute_coordinates"], status["absolute_extrude"]))
            elif name == "_CHANGE_FILAMENT" and self.scenario == "sd_ifs":
                # Внешний IFS сообщил макросу о завершении смены.
                dispatch.run_script_from_command("END_CHANGE_FILAMENT")
            elif name == "TURN_OFF_HEATERS":
                for heater in heaters:
                    set_target(heater, 0.)
            elif name == "TEMPERATURE_WAIT" and fail_bed_wait and args["SENSOR"] == "heater_bed":
                raise gcmd.error("Ошибка нагрева стола")
            elif model is not None and name == "TEMPERATURE_WAIT":
                temp = p[gcmd.get("SENSOR")]["temperature"]
                self.assertGreaterEqual(temp, gcmd.get_float("MINIMUM", float("-inf")))
                self.assertLessEqual(temp, gcmd.get_float("MAXIMUM", float("inf")))
            elif name in ("SET_GCODE_OFFSET", "_SET_GCODE_OFFSET"):
                origin = p["gcode_move"]["homing_origin"]
                for axis in ("x", "y", "z"):
                    if axis.upper() in args:
                        origin[axis] = float(args[axis.upper()])
                    elif axis.upper() + "_ADJUST" in args:
                        origin[axis] += float(args[axis.upper() + "_ADJUST"])

        # К регистратору подключаются реальные макросы и pause_resume.
        # Команды исполнительных устройств останавливаются на их границе.
        stubs = ("RESPOND", "RUN_SHELL_COMMAND",
                 "M400", "G1", "G90", "M82", "M83", "ZCONTROL_ON", "ZCONTROL_OFF", "ZCONTROL_Z",
                 "M140", "SET_HEATER_TEMPERATURE", "TEMPERATURE_WAIT", "TURN_OFF_HEATERS",
                 "SET_FAN_SPEED", "SET_IDLE_TIMEOUT", "SAVE_GCODE_STATE",
                 "RESTORE_GCODE_STATE", "_T_GOTO_TRASH", "SET_FILAMENT_SENSOR",
                 "M104", "M106", "M220", "M221", "SET_VELOCITY_LIMIT", "SET_SKEW",
                 "EXCLUDE_OBJECT_DEFINE", "G92", "SET_GCODE_OFFSET", "ZCONTROL_AUTO",
                 "LOAD_CELL_TARE", "_LOAD_CELL_TARE", "SET_INPUT_SHAPER", "SDCARD_ENABLE_FFM", "TEST_AFTER_START",
                 "SET_SERVO", "_T_IN", "_T_OUT", "IFS_F18",
                 "IFS_MOTION_ON", "IFS_SWITCH_ON", "QUERY_PROBE",
                 "FLASHFORGE_LOAD_CELL_TARE", "RESET_FILAMENT_SENSOR", "SET_PIN", "G4",
                 "_CHANGE_FILAMENT", "_T_CHANGE_FILAMENT", "SDCARD_SET_PAUSE_STATE",
                 "SDCARD_CLEAR_REFUELLING", "M114", "SD_TEST_MARK")
        aliases = {"PAUSE", "RESUME", "CANCEL_PRINT", "SET_FAN_SPEED", "SET_IDLE_TIMEOUT",
                   "SAVE_GCODE_STATE", "SET_FILAMENT_SENSOR", "SET_GCODE_OFFSET"}
        if self.scenario != "default":
            if model is None:
                host.objects["gcode_move"] = SimpleNamespace(get_status=lambda _: {
                    **p["gcode_move"], "position": SimpleNamespace(e=0.), "extrude_factor": 1.,
                })
            stats = load_module(directory, "extras/print_stats.py").load_config(
                host.section(cfg, "printer"))
            host.objects["print_stats"] = stats
            cfg.set("virtual_sdcard", "path", str(variables_file.parent))
            source = virtual_sd_source(tree, directory, self.new)
            if mutation and mutation.section == "virtual_sdcard.py":
                original = source.read_text()
                source = variables_file.with_name(source.name)
                source.write_text(mutate_source(original, mutation))
            sd = load_virtual_sd(source, tree, self.context.work).load_config(
                host.section(cfg, "virtual_sdcard"))
            host.objects["virtual_sdcard"] = sd
            # В этой цепочке ввод синхронный. SD-карта проверяет занятость
            # диспетчера перед чтением каждой строки.
            if self.scenario != "cancel_lifecycle":
                dispatch.get_mutex().test = lambda: False
            aliases.update(("SDCARD_PRINT_FILE", "SDCARD_RESET_FILE", "M24",
                            "M25", "SET_PRINT_STATS_INFO"))
        if model is not None:
            stubs += ("M107",)
        for name in stubs:
            if name not in dispatch.ready_gcode_handlers:
                dispatch.register_command(name, hardware)
        for callback in host.handlers["klippy:connect"]:
            owner = callback.__self__
            alias = getattr(owner, "alias", None)
            if model is not None and alias in ("SAVE_GCODE_STATE", "SET_GCODE_OFFSET"):
                # Эти rename_existing уже подключены MotionModel.
                continue
            if owner is pause or alias in aliases:
                callback()
        duration = (1. if screen else 4.) if self.profile.repo == "z_c5pro" else 10.
        clock, timers = boot_printer(m, directory, variables_file.with_name("native.json"),
                                    zmod_module, hardware, duration)
        if self.scenario == "default":
            # Проверяем регистрацию после реального klippy:ready во всех режимах.
            mod = host.objects["zmod"]
            self.assertIn("CANCEL", dispatch.ready_gcode_handlers)
            responses = []
            dispatch.register_output_handler(responses.append)
            if self.new:
                self.assertTrue(dispatch.cancel_enabled)
                with patch.object(dispatch, "request_cancel") as request:
                    dispatch.run_script("CANCEL")
                    request.assert_called_once_with()
            else:
                command = ("SAVE_ZMOD_DATA KLIPPER_C5=1" if mod.c5pro
                           else "UPDATE_MCU FORCE=new")
                for lang, expected in (
                        ("ru", f"Используйте {command} для перехода на новый Klipper и использования CANCEL."),
                        ("en", f"Use {command} to switch to the new Klipper and enable CANCEL."),
                        ("de", f"Use {command} to switch to the new Klipper and enable CANCEL.")):
                    with patch.object(mod, "lang", lang):
                        responses.clear()
                        dispatch.run_script("CANCEL")
                        self.assertTrue(any(expected in msg for msg in responses), responses)
        if self.scenario == "cancel_lifecycle":
            # Инициализация остаётся виртуальной, но ожидание mutex и SD
            # выполняет настоящий reactor соответствующего Klipper.
            native = SimpleNamespace(get_ffi=lambda: (None, SimpleNamespace(
                get_monotonic=time.monotonic)))
            with patch.dict(sys.modules, {"chelper": native,
                                          "util": SimpleNamespace(
                                              set_nonblock=lambda fd: os.set_blocking(fd, False))}):
                reactor = load_module(directory, "reactor.py").PollReactor()
                p["toolhead"]["homed_axes"] = "xyz"
                mod = host.objects["zmod"]
                host.get_state_message = lambda: ("Printer is ready", "ready")
                host.reactor = mod.reactor = sd.reactor = stats.reactor = reactor
                dispatch.mutex = mutex = reactor.mutex()
                self.check_cancel_lifecycle(host, dispatch, mod, sd, stats, pause, reactor,
                                            mutex, variables_file, marks, calls, heaters, zmod_module,
                                            directory)
            return
        if self.scenario == "md5_lifecycle":
            # Реальные VirtualSD, CHECK_MD5, START_PRINT, SAVE_VARIABLE и
            # CANCEL_PRINT. Не подменяем отмену или остановку SD.
            save = host.objects["save_variables"]
            mod = host.objects["zmod"]
            self.assertIn("CHECK_MD5", dispatch.ready_gcode_handlers)
            self.assertEqual(save.allVariables["force_md5"], 1)
            first = variables_file.with_name("md5-first.gcode")
            second = variables_file.parent / "3mf_print/md5-second.gcode"
            second.parent.mkdir(exist_ok=True)
            valid = b"CHECK_MD5 DELETE=True\nSD_TEST_MARK ID=1\n"
            first.write_bytes(valid + b"; MD5: " + hashlib.md5(valid).hexdigest().encode() + b"\n")
            dispatch.run_script(f'CHECK_MD5 FILENAME="{first}" DELETE=True')
            self.assertEqual(save.allVariables["check_md5"], 1)
            dispatch.run_script("M23 md5-first.gcode\nM24")
            clock.advance(clock.now)
            self.assertEqual(marks, [1])
            self.assertEqual(stats.state, "complete")
            self.assertIsNone(sd.current_file)
            # Завершение текущей печати сбрасывает флаг через _STOP.
            dispatch.run_script("_STOP")
            self.assertEqual(save.allVariables["check_md5"], 0)
            payload = b"START_PRINT BED_TEMP=60 EXTRUDER_TEMP=210\nSD_TEST_MARK ID=2\n"
            second.write_bytes(payload + b"; MD5: " + b"0" * 32 + b"\n")
            host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
            if client["c5pro"] and screen:
                # Обмен данными о головах с родной платой — аппаратная граница.
                dispatch.register_command("_T_PREPARE_RESTORE", None)
                dispatch.register_command("_T_PREPARE_RESTORE", hardware)
            heaters.update(heater_bed=60., extruder=210.)
            calls.clear()
            reason = cfg.get("zmod", "md5_deleted").replace("{filename}", str(second))
            with self.assertLogs(level=logging.WARNING) as log:
                dispatch.run_script("M23 /3mf_print/md5-second.gcode\nM24")
                clock.advance(clock.now)
            self.assertTrue(all(record.getMessage().rstrip().endswith(reason)
                                for record in log.records), log.output)
            self.assertEqual(marks, [1])
            self.assertFalse(second.exists())
            self.assertFalse(sd.is_active())
            self.assertIsNone(sd.current_file)
            self.assertEqual(sd.file_position, 0)
            self.assertEqual(stats.state, "cancelled")
            self.assertEqual(save.allVariables["check_md5"], 0)
            self.assertEqual(set(heaters.values()), {0.})
            self.assertFalse(pause.is_paused)
            self.assertIn("CANCEL_PRINT", host.chained)
            self.assertIn("_STOP", host.chained)

            # После настоящей отмены тот же файл снова проверяется и читается.
            dispatch.run_script("M23 md5-first.gcode\nM24")
            clock.advance(clock.now)
            self.assertEqual(marks, [1, 1])
            self.assertEqual(stats.state, "complete")
            self.assertIsNone(sd.current_file)
            self.assertEqual(save.allVariables["check_md5"], 1)
            return
        if self.scenario == "sd_ifs":
            file = variables_file.with_name("ifs.gcode")
            prefix = "T1 ; смена прутка\nSD_TEST_MARK ID=1\nPAUSE\n"
            file.write_text(prefix + "SD_TEST_MARK ID=2\nEND_PRINT\n", encoding="utf-8")
            dispatch.run_script("M23 ifs.gcode\nSDCARD_ENABLE_FFM ENABLE=1\nM24")
            clock.advance(clock.now)
            self.assertEqual(stats.state, "paused")
            self.assertEqual(marks, [1])
            expected = len(prefix.encode("utf-8"))
            if sd.file_position != expected:
                raise ContractViolation("sd.ifs_offset",
                                        f"Смещение после смены и паузы: {sd.file_position}, ожидается {expected}")
            self.assertEqual(sd.get_status(clock.now)["channel"], 1)
            self.assertFalse(sd.change_filament)
            dispatch.run_script("RESUME")
            clock.advance(clock.now)
            self.assertEqual(marks, [1, 2])
            self.assertEqual(stats.state, "complete")
            self.assertIsNone(sd.current_file)
            self.assertEqual(sd.file_position, file.stat().st_size)
            self.assertFalse(pause.is_paused)
            self.assertEqual(set(heaters.values()), {0.})
            self.assertEqual(sum(name == "_CHANGE_FILAMENT" for name, _, _ in calls), 1)
            return
        if self.scenario == "sd_control":
            # Проверка SD-контроля после подготовки принтера; START_PRINT
            # и аппаратная механика остаются в отдельных группах.
            p["toolhead"]["homed_axes"] = "xyz"
            file = variables_file.with_name("control.gcode")
            prefix = "; начало печати\nSD_TEST_MARK ID=1\nPAUSE\n"
            tail = "SD_TEST_MARK ID=2\n"
            file.write_text(prefix + tail, encoding="utf-8")
            for cancel in (True, False):
                marks.clear()
                heaters.update(heater_bed=60., extruder=210.)
                dispatch.run_script("M23 control.gcode\nM24")
                clock.advance(clock.now)
                if (stats.state != "paused" or not pause.is_paused
                        or not pause.sd_paused or sd.current_file is None
                        or sd.is_active() or marks != [1]):
                    raise ContractViolation("sd.pause",
                                            f"Пауза: state={stats.state}, marks={marks}")
                expected = len(prefix.encode("utf-8"))
                if sd.file_position != expected:
                    raise ContractViolation("sd.control_offset",
                                            f"Позиция после PAUSE: {sd.file_position}, ожидалось {expected}")
                saved = sum(name == "SAVE_GCODE_STATE" and args.get("NAME") == "PAUSE_STATE"
                            for name, args, _ in calls)
                dispatch.run_script("PAUSE")
                self.assertEqual(sd.file_position, expected)
                self.assertEqual(sum(name == "SAVE_GCODE_STATE" and args.get("NAME") == "PAUSE_STATE"
                                     for name, args, _ in calls), saved)
                if cancel:
                    dispatch.run_script("CANCEL_PRINT")
                    self.assertEqual(stats.state, "cancelled")
                    if sd.file_position != 0 or sd.file_size != 0:
                        raise ContractViolation("sd.cancel_offset",
                                                f"После отмены position={sd.file_position}, size={sd.file_size}")
                    self.assertEqual(set(heaters.values()), {0.})
                    self.assertEqual(marks, [1])
                    clock.advance(clock.now)
                    self.assertEqual(marks, [1])
                else:
                    calls.clear()
                    dispatch.run_script("RESUME")
                    if not sd.is_active():
                        raise ContractViolation("sd.resume", "RESUME не запустил чтение файла")
                    restores = [args for name, args, _ in calls
                                if name == "RESTORE_GCODE_STATE" and args.get("NAME") == "PAUSE_STATE"]
                    if len(restores) != 1 or restores[0].get("MOVE") != "1":
                        raise ContractViolation("pause.restore", "Нет восстановления PAUSE_STATE MOVE=1")
                    clock.advance(clock.now)
                    self.assertEqual(marks, [1, 2])
                    self.assertEqual(stats.state, "complete")
                    self.assertEqual(sd.file_position, file.stat().st_size)
                if pause.is_paused or pause.pause_command_sent:
                    raise ContractViolation("pause.clear", "Флаги паузы остались после завершения")
                self.assertIsNone(sd.current_file)
                self.assertFalse(sd.is_active())
            # Новый файл не должен наследовать позицию или состояние паузы.
            next_file = file.with_name("next.gcode")
            next_file.write_text("SD_TEST_MARK ID=3\n", encoding="utf-8")
            dispatch.run_script("M23 next.gcode\nM24")
            clock.advance(clock.now)
            self.assertEqual(marks, [1, 2, 3])
            self.assertEqual(stats.state, "complete")
            self.assertEqual(sd.file_position, next_file.stat().st_size)
            self.assertIsNone(sd.current_file)
            self.assertFalse(pause.is_paused)
            return
        if motion_lifecycle:
            self.assertEqual(stats.state, "standby")
            self.assertEqual(model.gcode_move.get_status()["absolute_coordinates"], True)
            host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
            file = variables_file.with_name("motion.gcode")
            start = "START_PRINT BED_TEMP=60 EXTRUDER_TEMP=210\n"
            body = ("G90\nM83\nG92 E0\nG1 X60 Y70 Z1 E1 F1200\n"
                    "SD_TEST_MARK ID=1\nPAUSE\nG1 X61 Y72 E1 F1200\n"
                    "SD_TEST_MARK ID=2\nEND_PRINT\n")
            file.write_text(start + body, encoding="utf-8")
            # При ошибке нагрева до детали не должно дойти ни движение, ни E.
            fail_bed_wait = True
            model.moves.clear()
            with self.assertLogs(level=logging.WARNING) as log:
                dispatch.run_script("SDCARD_PRINT_FILE FILENAME=motion.gcode")
                clock.advance(clock.now)
            self.assertEqual({entry.getMessage() for entry in log.records}, {"Ошибка нагрева стола"})
            self.assertEqual(stats.state, "error")
            self.assertEqual(stats.error_message, "Ошибка нагрева стола")
            self.assertEqual(marks, [])
            self.assertFalse(any(pos[:3] == (60., 70., 1.) for pos, _ in model.moves))
            self.assertFalse(sd.is_active())
            self.assertFalse(pause.is_paused)
            fail_bed_wait = False

            # Две полноценные печати после ошибки: отмена и нормальный EOF.
            for cancel, bed, hotend in ((True, 60., 210.), (False, 70., 225.)):
                file.write_text(f"START_PRINT BED_TEMP={bed} EXTRUDER_TEMP={hotend}\n" + body,
                                encoding="utf-8")
                host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
                marks.clear()
                print_marks.clear()
                model.moves.clear()
                calls.clear()
                dispatch.run_script("SDCARD_PRINT_FILE FILENAME=motion.gcode")
                clock.advance(clock.now)
                self.assertEqual(stats.state, "paused")
                self.assertTrue(pause.is_paused)
                self.assertEqual(marks, [1])
                pos, targets, absolute, absolute_e = print_marks[0]
                self.assertEqual(pos, (60., 70., 1., 1.))
                self.assertEqual((absolute, absolute_e), (True, False))
                self.assertEqual((targets["heater_bed"], targets["extruder"]), (bed, hotend))
                self.assertEqual(heaters["extruder"], 0.)
                self.assertGreater(model.gcode_move.get_status()["gcode_position"][2], 1.)
                self.assertIn("_START_PRINT", host.chained)
                if self.scenario == "sd_prime_lifecycle":
                    self.assertIn("_CLEAR1", host.chained)
                    # Линия очистки выполняется до детали, реальными G1.
                    self.assertTrue(any(pos[0] == -55. and pos[1] == -110.
                                        for pos, _ in model.moves))
                if cancel:
                    dispatch.run_script("CANCEL_PRINT")
                    self.assertEqual(stats.state, "cancelled")
                    self.assertEqual(sd.file_position, 0)
                    self.assertEqual(marks, [1])
                else:
                    dispatch.run_script("RESUME")
                    # Реальный RESTORE_GCODE_STATE до чтения следующей строки.
                    pos = model.gcode_move.get_status()["gcode_position"]
                    self.assertEqual(tuple(pos[:3]), (60., 70., 1.))
                    self.assertAlmostEqual(pos[3], 1.)
                    self.assertEqual(heaters["extruder"], hotend)
                    clock.advance(clock.now)
                    self.assertEqual(marks, [1, 2])
                    self.assertEqual(print_marks[1][0], (61., 72., 1., 2.))
                    self.assertEqual(stats.state, "complete")
                    self.assertEqual(sd.file_position, file.stat().st_size)
                    self.assertIn("END_PRINT", host.chained)
                    self.assertGreater(timers["_SDCARD_RESET_FILE"].timer_handler.wake, clock.now)
                self.assertFalse(pause.is_paused)
                self.assertIsNone(sd.current_file)
                self.assertFalse(sd.is_active())
                self.assertEqual(set(heaters.values()), {0.})
                self.assertIn("_COMMON_END_PRINT", host.chained)
                self.assertAlmostEqual(model.gcode_move.get_status()["gcode_position"][1],
                                       client["custom_park_y"])
                self.assertEqual(host.objects["gcode_macro _RESTORE_MOTION_LIMITS"].variables["saved"], 0)
            return
        if self.scenario == "sd_lifecycle":
            self.assertEqual(stats.state, "standby")
            self.assertEqual(host.objects["save_variables"].allVariables["clear"], "_CLEAR1")
            p["toolhead"]["homed_axes"] = "xyz"
            host.objects["gcode_macro _KAMP_Settings"].variables["fast"] = True
            file = variables_file.with_name("lifecycle.gcode")
            start = "START_PRINT BED_TEMP=60 EXTRUDER_TEMP=210\n"
            file.write_text(start + "SD_TEST_MARK ID=1\nPAUSE\nSD_TEST_MARK ID=2\nEND_PRINT\n")
            fail_bed_wait = True
            with self.assertLogs(level=logging.WARNING) as log:
                dispatch.run_script("SDCARD_PRINT_FILE FILENAME=lifecycle.gcode")
                clock.advance(clock.now)
            self.assertEqual({entry.getMessage() for entry in log.records}, {"Ошибка нагрева стола"})
            self.assertEqual(stats.state, "error")
            self.assertEqual(stats.error_message, "Ошибка нагрева стола")
            self.assertEqual(marks, [])
            self.assertFalse(sd.is_active())
            self.assertFalse(pause.is_paused)
            fail_bed_wait = False
            for cancel in (True, False):
                marks.clear()
                dispatch.run_script("SDCARD_PRINT_FILE FILENAME=lifecycle.gcode")
                clock.advance(clock.now)
                self.assertEqual(stats.state, "paused")
                self.assertTrue(pause.is_paused)
                self.assertIsNotNone(sd.current_file)
                self.assertEqual(marks, [1])
                self.assertGreater(sd.file_position, 0)
                self.assertFalse(sd.is_active())
                if cancel:
                    dispatch.run_script("CANCEL_PRINT")
                    self.assertEqual(stats.state, "cancelled")
                    self.assertEqual(sd.file_position, 0)
                    self.assertEqual(marks, [1])
                else:
                    dispatch.run_script("RESUME")
                    clock.advance(clock.now)
                    self.assertEqual(stats.state, "complete")
                    self.assertEqual(marks, [1, 2])
                    self.assertGreater(timers["_SDCARD_RESET_FILE"].timer_handler.wake, clock.now)
                self.assertFalse(pause.is_paused)
                self.assertIsNone(sd.current_file)
                self.assertFalse(sd.is_active())
                self.assertEqual(set(heaters.values()), {0.})
            return
        p["print_stats"]["state"] = "printing"
        sensor = host.objects["gcode_macro _CLIENT_VARIABLE"].variables.get("runout_sensor", "")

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

        p["print_stats"]["state"] = "printing"
        calls.clear()
        with self.expect_command_error(
                host.command_error, "Spaghetti restart is not allowed during printing",
                "SPAGHETTI"):
            dispatch.run_script("_SPAGHETTI_RESTART")
        self.assertEqual(calls, [])
        p["print_stats"]["state"] = "paused"
        calls.clear()
        dispatch.run_script("_SPAGHETTI_RESTART")
        self.assertTrue(any(name == "RUN_SHELL_COMMAND" and "S99spaghetti restart" in raw
                            for name, _, raw in calls))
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
            # В этом сценарии стенд моделирует уже распакованный первичный 3MF.
            dispatch.run_script("SAVE_VARIABLE VARIABLE=check_md5 VALUE=1")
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


    def check_cancel_lifecycle(self, host, dispatch, mod, sd, stats, pause, reactor,
                               mutex, variables_file, marks, calls, heaters, module, directory):
        reason = "Прервано ожидание"
        errors = []
        host.register_event_handler("gcode:command_error", lambda: errors.append(reason))

        def interrupted(gcmd):
            raise gcmd.error(reason)

        def nested(gcmd):
            dispatch.run_script_from_command("CANCEL_TEST_ERROR\nSD_TEST_MARK ID=90")

        def wait_for(predicate):
            deadline = reactor.monotonic() + 2.
            while not predicate():
                if reactor.monotonic() >= deadline:
                    raise AssertionError("Не дождались callback или освобождения mutex")
                reactor.pause(reactor.monotonic() + .001)

        def cancel(eventtime):
            dispatch.run_script("CANCEL_PRINT")

        def hold(gcmd):
            # CANCEL_PRINT должен ждать освобождения mutex, не захватывать
            # его повторно из выполняющегося обработчика SD.
            self.assertTrue(mutex.test())
            reactor.register_callback(cancel)
            wait_for(lambda: len(mutex.queue) == 1)
            self.assertTrue(sd.is_active())

        dispatch.register_command("CANCEL_TEST_ERROR", interrupted)
        dispatch.register_command("CANCEL_TEST_NESTED", nested)
        dispatch.register_command("CANCEL_TEST_HOLD", hold)
        file = variables_file.with_name("cancel.gcode")
        finished = []

        def scenario(eventtime):
            try:
                if self.screen:
                    self.check_cancel_request(host, dispatch, mod, sd, stats, pause, reactor,
                                              mutex, file, marks, calls, heaters, module,
                                              directory, wait_for)
                    self.check_cancel_mesh(host, dispatch, reactor, mutex, marks,
                                           directory, wait_for)
                    finished.append(True)
                    return
                # Один command_error проходит через оба уровня, хвосты
                # обоих скриптов не выполняются, mutex освобождается.
                with self.expect_command_error(host.command_error, reason):
                    dispatch.run_script("CANCEL_TEST_NESTED\nSD_TEST_MARK ID=91")
                self.assertEqual(errors, [reason, reason])
                self.assertEqual(marks, [])
                self.assertFalse(mutex.test())

                file.write_text("SD_TEST_MARK ID=1\nCANCEL_TEST_NESTED\nSD_TEST_MARK ID=2\n")
                with self.assertLogs(level=logging.WARNING) as log, \
                        patch.object(sd.on_error_gcode, "render",
                                     wraps=sd.on_error_gcode.render) as on_error:
                    dispatch.run_script("M23 cancel.gcode\nM24")
                    wait_for(lambda: not sd.is_active())
                    on_error.assert_called_once()
                self.assertEqual([record.getMessage() for record in log.records], [reason, reason])
                self.assertTrue(all(record.levelno == logging.WARNING and not record.exc_info
                                    for record in log.records), log.output)
                self.assertEqual(marks, [1])
                self.assertEqual(stats.state, "error")
                self.assertEqual(stats.error_message, reason)
                self.assertEqual(errors, [reason] * 4)
                self.assertFalse(sd.cmd_from_sd)
                self.assertFalse(mutex.test())
                dispatch.run_script("SDCARD_RESET_FILE")

                # Обычный CANCEL_PRINT, поставленный в очередь из другого
                # callback, отменяет активный файл ровно один раз.
                marks.clear()
                heaters.update(heater_bed=60., extruder=210.)
                file.write_text("SD_TEST_MARK ID=3\nCANCEL_TEST_HOLD\nSD_TEST_MARK ID=4\n")
                with patch.object(sd, "do_cancel", wraps=sd.do_cancel) as stop, \
                        patch.object(stats, "note_cancel", wraps=stats.note_cancel) as note:
                    dispatch.run_script("M23 cancel.gcode\nM24")
                    wait_for(lambda: not sd.is_active() and not mutex.test())
                    stop.assert_called_once()
                    note.assert_called_once()
                self.assertEqual(marks, [3])
                self.assertEqual(stats.state, "cancelled")
                self.assertIsNone(sd.current_file)
                self.assertFalse(sd.cmd_from_sd)
                self.assertFalse(pause.is_paused)
                self.assertEqual(set(heaters.values()), {0.})

                # Отменённый callback может уже ждать mutex. После отмены
                # новый запрос не должен быть очищен старым callback.
                prepared = "_ZMOD_PRINT_PREPARED COMMAND=RUN_SHELL_COMMAND CMD=zprint PARAMS="
                calls.clear()
                with mutex:
                    dispatch.run_script_from_command(prepared + "old")
                    wait_for(lambda: len(mutex.queue) == 1)
                    dispatch.run_script_from_command("_ZMOD_CANCEL_PREPARED")
                    dispatch.run_script_from_command(prepared + "new")
                    wait_for(lambda: len(mutex.queue) == 2)
                    self.assertEqual(calls, [])
                wait_for(lambda: not mutex.test() and mod._print_pending is None)
                starts = [args["PARAMS"] for name, args, _ in calls
                          if name == "RUN_SHELL_COMMAND" and args.get("CMD") == "zprint"]
                self.assertEqual(starts, ["new"])

                # Реальный async callback metascan; сеть и запуск потока
                # заменены только на границе запроса к Moonraker.
                save = host.objects["save_variables"]
                dispatch.run_script("SAVE_VARIABLE VARIABLE=check_md5 VALUE=0")
                marks.clear()
                with patch.object(module, "urlopen", return_value=nullcontext()), \
                        patch.object(module.threading, "Thread",
                            side_effect=lambda target, daemon: SimpleNamespace(start=target)):
                    with mutex:
                        mod.update_metadata_async("old.gcode", "SD_TEST_MARK ID=5")
                        wait_for(lambda: len(mutex.queue) == 1)
                        dispatch.run_script_from_command("_ZMOD_CANCEL_PREPARED")
                        mod.update_metadata_async("new.gcode", "SD_TEST_MARK ID=6")
                        wait_for(lambda: len(mutex.queue) == 2)
                        self.assertEqual(save.allVariables["check_md5"], 0)
                    wait_for(lambda: not mutex.test() and mod._metascan_pending is None)
                self.assertEqual(marks, [6])
                self.assertEqual(save.allVariables["check_md5"], 1)
                # Ошибка в уже допущенном callback не оставляет запрос активным.
                responses = []
                dispatch.register_output_handler(responses.append)
                with self.assertLogs(level=logging.WARNING) as log, \
                        patch.object(module, "urlopen", return_value=nullcontext()), \
                        patch.object(module.threading, "Thread",
                                     side_effect=lambda target, daemon: SimpleNamespace(start=target)):
                    mod.update_metadata_async("failure.gcode", "CANCEL_TEST_ERROR")
                    wait_for(lambda: not mutex.test() and mod._metascan_pending is None)
                self.assertEqual([record.getMessage() for record in log.records], [reason])
                self.assertTrue(all(record.levelno == logging.WARNING and not record.exc_info
                                    for record in log.records), log.output)
                self.assertTrue(any("3MF:" in msg and reason in msg for msg in responses))
                dispatch.run_script("_ZMOD_CHECK_PRINT_PREPARED")

                # После ошибки и отмены можно начать новый файл.
                file.write_text("SD_TEST_MARK ID=7\n")
                dispatch.run_script("M23 cancel.gcode\nM24")
                wait_for(lambda: not sd.is_active())
                self.assertEqual(marks, [6, 7])
                self.assertEqual(stats.state, "complete")
                self.assertIsNone(sd.current_file)
                self.assertFalse(mutex.test())
                if self.profile.repo in ("z_ff5m", "z_ad5x", "z_c5pro"):
                    self.check_cancel_request(host, dispatch, mod, sd, stats, pause, reactor,
                                              mutex, file, marks, calls, heaters, module,
                                              directory, wait_for)
                    self.check_cancel_mesh(host, dispatch, reactor, mutex, marks,
                                           directory, wait_for)
                finished.append(True)
            finally:
                reactor.end()

        reactor.register_callback(scenario)
        # Защита от зависания самого механизма ожидания mutex.
        reactor.register_callback(lambda eventtime: reactor.end(),
                                  reactor.monotonic() + 10.)
        try:
            reactor.run()
            self.assertEqual(finished, [True])
        finally:
            reactor.finalize()

    def check_cancel_request(self, host, dispatch, mod, sd, stats, pause, reactor,
                             mutex, file, marks, calls, heaters, module, directory, wait_for):
        self.assertIn("CANCEL", dispatch.ready_gcode_handlers)
        reason = "Operation cancelled"
        errors = []
        host.register_event_handler("gcode:command_error", lambda: errors.append(reason))
        host.is_shutdown = lambda: False
        toolhead = host.lookup_object("toolhead")
        toolhead.get_last_move_time = reactor.monotonic
        host.objects["toolhead"] = toolhead
        if self.profile.repo == "z_c5pro":
            package = ModuleType("_cancel_c5_heaters")
            package.__path__ = [str(directory / "extras")]
            with patch.dict(sys.modules, {package.__name__: package}):
                heater_module = importlib.import_module(package.__name__ + ".heaters")
        else:
            heater_module = load_module(directory, "extras/heaters.py")
        actual = heater_module.PrinterHeaters.__new__(heater_module.PrinterHeaters)
        actual.printer = host
        actual.reactor = reactor
        actual.active_heating_extruders = []
        actual.pending_extruders = []
        actual.max_heating_extruders = 1
        actual.heaters = {
            name: SimpleNamespace(
                get_name=lambda name=name: name,
                check_busy=lambda eventtime, name=name: heaters[name] != 0.,
                get_temp=lambda eventtime: (25., 210.),
                set_temp=lambda target, name=name: heaters.__setitem__(name, target))
            for name in heaters
        }
        actual._get_temp = lambda eventtime: "T:25 /210"
        actual.available_heaters = list(heaters)
        actual.available_sensors = list(heaters)
        actual.available_monitors = []
        host.objects["heaters"] = actual

        def request(eventtime):
            self.assertTrue(mutex.test())
            pause._handle_cancel_request(None)
            self.assertTrue(mutex.test())
            self.assertIs(dispatch.cancel_requested, True)
            self.assertEqual(set(heaters.values()), {0.})
            # Повторный запрос тоже сразу отключает нагрев.
            heaters["heater_bed"] = 60.
            dispatch.run_script("cancel")
            self.assertEqual(set(heaters.values()), {0.})

        def heat(gcmd):
            reactor.register_callback(request)
            actual._wait_for_temperature(actual.heaters["extruder"])

        def sensor(gcmd):
            reactor.register_callback(request)
            actual.cmd_TEMPERATURE_WAIT(gcmd)

        def nested_heat(gcmd):
            dispatch.run_script_from_command("CANCEL_TEST_HEAT\nSD_TEST_MARK ID=80")

        dispatch.register_command("CANCEL_TEST_HEAT", heat)
        dispatch.register_command("CANCEL_TEST_SENSOR", sensor)
        dispatch.register_command("CANCEL_TEST_HEAT_NESTED", nested_heat)
        cancel_print = dispatch.ready_gcode_handlers["CANCEL_PRINT"]
        cancellations = []

        def counted(gcmd):
            cancellations.append(True)
            # Первый CANCEL_PRINT уже получил mutex, но файл ещё открыт.
            self.assertTrue(mutex.test())
            self.assertFalse(sd.is_active())
            self.assertIsNotNone(sd.current_file)
            self.assertIs(dispatch.cancel_requested, False)
            if len(cancellations) == 1:
                heaters["extruder"] = 210.
                dispatch.run_script("CANCEL")
                self.assertIs(dispatch.cancel_requested, True)
                self.assertEqual(set(heaters.values()), {0.})
            cancel_print(gcmd)

        marks.clear()
        heaters.update(heater_bed=60., extruder=210., chamber_heater=45.)
        file.write_text("SD_TEST_MARK ID=11\nCANCEL_TEST_HEAT_NESTED\nSD_TEST_MARK ID=12\n")
        with self.assertLogs(level=logging.WARNING) as log, \
                patch.dict(dispatch.ready_gcode_handlers, {"CANCEL_PRINT": counted}), \
                patch.object(sd, "do_cancel", wraps=sd.do_cancel) as stop, \
                patch.object(stats, "note_cancel", wraps=stats.note_cancel) as note, \
                patch.object(sd.on_error_gcode, "render",
                             wraps=sd.on_error_gcode.render) as on_error:
            dispatch.run_script("M23 cancel.gcode\nM24")
            wait_for(lambda: not sd.is_active() and not mutex.test()
                     and not dispatch.cancel_requested)
            stop.assert_called_once()
            note.assert_called_once()
            on_error.assert_not_called()
        self.assertEqual([record.getMessage() for record in log.records], [reason] * 2)
        self.assertEqual(errors, [reason] * 2)
        self.assertEqual(cancellations, [True])
        self.assertEqual(marks, [11])
        self.assertEqual(stats.state, "cancelled")
        self.assertIsNone(sd.current_file)
        self.assertEqual(sd.file_position, 0)
        self.assertFalse(sd.cmd_from_sd)
        self.assertFalse(pause.is_paused)
        self.assertFalse(pause.sd_paused)
        self.assertEqual(set(heaters.values()), {0.})

        # Вне печати TEMPERATURE_WAIT прерывается без парковки.
        heaters["heater_bed"] = 60.
        with patch.dict(dispatch.ready_gcode_handlers, {"CANCEL_PRINT": counted}):
            with self.expect_command_error(host.command_error, reason):
                dispatch.run_script("CANCEL_TEST_SENSOR SENSOR=heater_bed MINIMUM=60\n"
                                    "SD_TEST_MARK ID=13")
            wait_for(lambda: not mutex.test() and not dispatch.cancel_requested)
        self.assertEqual(cancellations, [True])
        self.assertEqual(marks, [11])
        self.assertEqual(set(heaters.values()), {0.})

        # Callback подготовки уже ждёт mutex перед получением CANCEL.
        calls.clear()
        with self.assertNoLogs(level=logging.WARNING):
            with mutex:
                dispatch.run_script_from_command(
                    "_ZMOD_PRINT_PREPARED COMMAND=RUN_SHELL_COMMAND CMD=zprint PARAMS=old")
                wait_for(lambda: len(mutex.queue) == 1)
                dispatch.run_script("CANCEL")
            wait_for(lambda: not mutex.test() and not dispatch.cancel_requested)
        self.assertIsNone(mod._print_pending)
        self.assertFalse(any(name == "RUN_SHELL_COMMAND" and args.get("CMD") == "zprint"
                             for name, args, _ in calls))

        save = host.objects["save_variables"]
        dispatch.run_script("SAVE_VARIABLE VARIABLE=check_md5 VALUE=0")
        with self.assertNoLogs(level=logging.WARNING), \
                patch.object(module, "urlopen", return_value=nullcontext()), \
                patch.object(module.threading, "Thread",
                             side_effect=lambda target, daemon: SimpleNamespace(start=target)):
            with mutex:
                mod.update_metadata_async("cancel.gcode", "SD_TEST_MARK ID=14")
                wait_for(lambda: len(mutex.queue) == 1)
                dispatch.run_script("CANCEL")
            wait_for(lambda: not mutex.test() and not dispatch.cancel_requested)
        self.assertIsNone(mod._metascan_pending)
        self.assertEqual(save.allVariables["check_md5"], 0)
        self.assertEqual(marks, [11])

        file.write_text("SD_TEST_MARK ID=15\n")
        dispatch.run_script("M23 cancel.gcode\nM24")
        wait_for(lambda: not sd.is_active())
        self.assertEqual(marks, [11, 15])
        self.assertEqual(stats.state, "complete")
        self.assertIsNone(sd.current_file)

        # Обычный вложенный макрос не прерывается, следующая строка SD не читается.
        def ordinary(gcmd):
            reactor.register_callback(request)
            wait_for(lambda: dispatch.cancel_requested)
            dispatch.run_script_from_command("SD_TEST_MARK ID=31")

        dispatch.register_command("CANCEL_TEST_ORDINARY", ordinary)
        marks.clear()
        file.write_text("CANCEL_TEST_ORDINARY\nSD_TEST_MARK ID=32\n")
        dispatch.run_script("M23 cancel.gcode\nM24")
        wait_for(lambda: not sd.is_active() and not mutex.test()
                 and not dispatch.cancel_requested)
        self.assertEqual(marks, [31])
        self.assertEqual(stats.state, "cancelled")
        self.assertEqual(sd.file_position, 0)
        self.assertEqual(sd.file_size, 0)
        self.assertIsNone(sd.current_file)
        self.assertFalse(sd.cmd_from_sd)

        # GuppyScreen сбрасывает файл после отмены, включая print_stats.
        def cancel_and_reset(eventtime):
            pause._handle_cancel_request(None)
            self.assertTrue(dispatch.cancel_requested)
            dispatch.run_script("SDCARD_RESET_FILE")

        def guppy_heat(gcmd):
            reactor.register_callback(cancel_and_reset)
            actual._wait_for_temperature(actual.heaters["extruder"])

        dispatch.register_command("CANCEL_TEST_GUPPY", guppy_heat)
        marks.clear()
        heaters["extruder"] = 210.
        file.write_text("CANCEL_TEST_GUPPY\nSD_TEST_MARK ID=34\n")
        with self.assertLogs(level=logging.WARNING):
            dispatch.run_script("M23 cancel.gcode\nM24")
            wait_for(lambda: not sd.is_active() and not mutex.test()
                     and not dispatch.cancel_requested)
        self.assertEqual(marks, [])
        self.assertEqual(stats.state, "standby")
        self.assertIsNone(sd.current_file)
        self.assertEqual(set(heaters.values()), {0.})

        # После сброса файла можно сразу повторно запустить печать.
        file.write_text("SD_TEST_MARK ID=35\n")
        dispatch.run_script("M23 cancel.gcode\nM24")
        wait_for(lambda: not sd.is_active())
        self.assertEqual(marks, [35])
        self.assertEqual(stats.state, "complete")
        self.assertIsNone(sd.current_file)
        self.assertFalse(dispatch.cancel_requested)

        # При отключённом механизме API сохраняет штатный маршрут.
        with patch.object(dispatch, "cancel_enabled", False), \
                patch.object(dispatch, "run_script") as run:
            pause._handle_cancel_request(None)
            run.assert_called_once_with("CANCEL_PRINT")

        if self.profile.repo == "z_c5pro":
            # Очередь нагрева очищается до освобождения mutex.
            heaters["extruder1"] = 0.
            actual.heaters["extruder1"] = SimpleNamespace(
                get_name=lambda: "extruder1",
                set_temp=lambda target: heaters.__setitem__("extruder1", target),
                check_busy=lambda eventtime: heaters["extruder1"] != 0.)
            toolhead.register_lookahead_callback = lambda callback: None
            def queued_heat(gcmd):
                heaters["extruder"] = 210.
                actual.active_heating_extruders = ["extruder"]
                reactor.register_callback(request)
                actual.set_temperature(actual.heaters["extruder1"], 210., wait=True)
            dispatch.register_command("CANCEL_TEST_QUEUE", queued_heat)
            with self.expect_command_error(host.command_error, reason):
                dispatch.run_script("CANCEL_TEST_QUEUE")
            wait_for(lambda: not mutex.test() and not dispatch.cancel_requested)
            self.assertEqual(actual.active_heating_extruders, [])
            self.assertEqual(actual.pending_extruders, [])
            self.assertEqual(set(heaters.values()), {0.})

            # Проверяем диспетчеризацию fast_G1, подменяя только C-парсер
            # и физическое движение. Текущий ход завершается, следующий нет.
            moves = []
            def fast_move(x=None, y=None, z=None, e=None, f=None):
                moves.append(x)
                reactor.register_callback(request)
                wait_for(lambda: dispatch.cancel_requested)
            def parse(line, length, params):
                params.X = float(line.split(b"X")[1])
                return 0
            params = SimpleNamespace(has_X=True, has_Y=False, has_Z=False,
                                     has_E=False, has_F=False)
            marks.clear()
            file.write_text("G1 X10\nG1 X20\nSD_TEST_MARK ID=33\n")
            with patch.object(sd, "gcode_move", SimpleNamespace(fast_G1=fast_move)), \
                    patch.object(sd, "_g1_params", params), \
                    patch.object(sd, "chelper_lib", SimpleNamespace(gcode_parse_g1=parse)):
                dispatch.run_script("M23 cancel.gcode\nM24")
                wait_for(lambda: not sd.is_active() and not mutex.test()
                         and not dispatch.cancel_requested)
            self.assertEqual(moves, [10.])
            self.assertEqual(marks, [])
            self.assertEqual(stats.state, "cancelled")
            self.assertIsNone(sd.current_file)

        # Смена IFS с родным экраном требует отдельной аппаратной проверки.
        if self.profile.repo == "z_ad5x" and not self.screen:
            # Реальный перехват T-команды и макрос смены; вместо физической
            # операции IFS ждём нагрев. Отдельно проверяем ожидание ответа IFS.
            def request_ifs(eventtime):
                self.assertTrue(sd.change_filament)
                self.assertFalse(mutex.test())
                dispatch.run_script("CANCEL")
                self.assertEqual(set(heaters.values()), {0.})

            for command, handler, warnings in (
                    ("M400", heat, 1),
                    ("_CHANGE_FILAMENT", heat, 2),
                    ("_CHANGE_FILAMENT", lambda gcmd: reactor.register_callback(
                        request_ifs), 0)):
                marks.clear()
                heaters.update(heater_bed=60., extruder=210., chamber_heater=45.)
                file.write_text("SD_TEST_MARK ID=21\nT1\nSD_TEST_MARK ID=22\n")
                original = dispatch.ready_gcode_handlers[command]

                def during_change(gcmd):
                    if sd.is_active() and sd.cmd_from_sd and sd.current_file is not None:
                        handler(gcmd)
                    else:
                        original(gcmd)

                with patch.dict(dispatch.ready_gcode_handlers, {command: during_change}), \
                        patch.object(sd, "do_cancel", wraps=sd.do_cancel) as stop, \
                        patch.object(stats, "note_cancel", wraps=stats.note_cancel) as note, \
                        patch.object(sd.on_error_gcode, "render",
                                     wraps=sd.on_error_gcode.render) as on_error:
                    with self.assertLogs(level=logging.WARNING) if warnings else \
                            self.assertNoLogs(level=logging.WARNING) as log:
                        dispatch.run_script("M23 cancel.gcode\nSDCARD_SET_CHANNEL CHANNEL=0\n"
                                            "SDCARD_ENABLE_FFM ENABLE=1\nM24")
                        wait_for(lambda: not sd.is_active() and not mutex.test()
                                 and not dispatch.cancel_requested)
                    if warnings:
                        self.assertEqual([r.getMessage() for r in log.records], [reason] * warnings)
                    stop.assert_called_once()
                    note.assert_called_once()
                    on_error.assert_not_called()
                self.assertEqual(marks, [21])
                self.assertEqual(stats.state, "cancelled")
                self.assertIsNone(sd.current_file)
                self.assertEqual(sd.file_position, 0)
                self.assertEqual(sd.load_channel, 0)
                self.assertFalse(sd.change_filament)
                self.assertFalse(sd.cmd_from_sd)
                self.assertFalse(pause.is_paused)
                self.assertEqual(set(heaters.values()), {0.})

            file.write_text("SD_TEST_MARK ID=23\n")
            dispatch.run_script("M23 cancel.gcode\nM24")
            wait_for(lambda: not sd.is_active())
            self.assertEqual(marks, [21, 23])
            self.assertEqual(stats.state, "complete")
            self.assertIsNone(sd.current_file)

    def check_cancel_mesh(self, host, dispatch, reactor, mutex, marks,
                          directory, wait_for):
        # Отдельное пространство имён для относительных импортов Klipper.
        import configparser
        from copy import deepcopy
        package = ModuleType("_cancel_mesh_klipper")
        package.__path__ = [str(directory / "extras")]
        with patch.dict(sys.modules, {package.__name__: package,
                                     "pins": load_module(directory, "pins.py")}):
            mesh_module = importlib.import_module(package.__name__ + ".bed_mesh")
            probe_module = mesh_module.probe
        cfg = configparser.ConfigParser()
        cfg.read_dict({"bed_mesh": {"mesh_min": "10,10", "mesh_max": "30,30",
                                    "probe_count": "3,3"},
                       "probe": {"z_offset": "0"}})
        config = host.section(cfg, "bed_mesh")
        probe_config = host.section(cfg, "probe")
        position = [0., 0., 5., 0.]
        events = []
        results = []
        cancel_at = None
        count = 0

        def move(coords, speed):
            for i, value in enumerate(coords):
                if value is not None:
                    position[i] = value
            events.append(("move", tuple(position)))

        def request(eventtime):
            self.assertTrue(mutex.test())
            dispatch.run_script("CANCEL")
            self.assertTrue(dispatch.cancel_requested)

        def measure(gcmd):
            nonlocal count
            count += 1
            position[2] = .1
            events.append(("probe", tuple(position)))
            if self.profile.repo == "z_c5pro":
                return_position = position[:3]
            else:
                results.append(probe_module.manual_probe.create_probe_result(position))
            if count == cancel_at:
                reactor.register_callback(request)
                wait_for(lambda: dispatch.cancel_requested)
            if self.profile.repo == "z_c5pro":
                return return_position

        def pull():
            values = results[:]
            results.clear()
            return values

        def end():
            events.append(("end", tuple(position)))

        hardware = SimpleNamespace(run_probe=measure, pull_probed_results=pull,
                                   end_probe_session=end)
        if self.profile.repo == "z_c5pro":
            session = probe_module.ProbeSessionHelper.__new__(probe_module.ProbeSessionHelper)
            session.printer = host
            session.mcu_probe = SimpleNamespace(multi_probe_begin=lambda: None,
                                                multi_probe_end=end)
            session.multi_probe_pending = False
            session.results = []
            session.get_probe_params = lambda gcmd=None: {
                "probe_speed": 5., "lift_speed": 5., "samples": 1,
                "sample_retract_dist": 2., "samples_tolerance": .1,
                "samples_tolerance_retries": 0, "samples_result": "average"}
            session._probe = measure
            host.register_event_handler("gcode:command_error", session._handle_command_error)
            params = session
        else:
            params = probe_module.ProbeParameterHelper(probe_config)
            session = probe_module.SampleAveragingHelper(
                probe_config, params, lambda gcmd: hardware)
        probe = SimpleNamespace(get_probe_params=params.get_probe_params,
                                get_offsets=probe_module.ProbeOffsetsHelper(probe_config).get_offsets,
                                start_probe_session=session.start_probe_session,
                                get_status=lambda eventtime: {"name": "probe"})
        writes = {}
        toolhead = SimpleNamespace(manual_move=move, get_position=lambda: position[:],
                                   get_last_move_time=reactor.monotonic,
                                   get_status=lambda eventtime: {"homed_axes": "xyz"})
        # Подменяем только границы стенда; построение и сохранение карты штатные.
        with patch.dict(host.objects, {"toolhead": toolhead, "probe": probe,
                        "configfile": SimpleNamespace(set=lambda section, key, value:
                                                      writes.__setitem__((section, key), value)),
                        "gcode_move": SimpleNamespace(set_move_transform=lambda transform: None,
                                                      reset_last_position=lambda: None)}):
            for name in ("BED_MESH_CALIBRATE", "BED_MESH_PROFILE", "BED_MESH_OUTPUT",
                         "BED_MESH_MAP", "BED_MESH_CLEAR", "BED_MESH_OFFSET"):
                dispatch.register_command(name, None)
            mesh = mesh_module.BedMesh(config)
            dispatch.run_script("BED_MESH_CALIBRATE PROFILE=existing")
            self.assertEqual(count, 9)
            self.assertIsNotNone(mesh.get_mesh())
            profiles = deepcopy(mesh.pmgr.get_profiles())
            saved = deepcopy(writes)
            self.assertIn("existing", profiles)

            def nested(gcmd):
                dispatch.run_script_from_command(
                    "BED_MESH_CALIBRATE PROFILE=unfinished\\nSD_TEST_MARK ID=90")

            dispatch.register_command("CANCEL_TEST_MESH", nested)
            for cancel_at in (4, 9):
                count = 0
                events.clear()
                marks.clear()
                with self.expect_command_error(host.command_error, "Operation cancelled"):
                    dispatch.run_script("CANCEL_TEST_MESH")
                wait_for(lambda: not mutex.test() and not dispatch.cancel_requested)
                self.assertEqual(count, cancel_at)
                self.assertEqual([event[0] for event in events[-3:]],
                                 ["probe", "move", "end"])
                self.assertEqual(events[-2][1][2], 5.)
                self.assertEqual(events[-1][1][2], 5.)
                self.assertEqual(sum(event[0] == "end" for event in events), 1)
                self.assertFalse(session.multi_probe_pending) if self.profile.repo == "z_c5pro" else self.assertIsNone(session.hw_probe_session)
                self.assertEqual(session.results, [])
                self.assertIsNone(mesh.get_mesh())
                self.assertEqual(mesh.pmgr.get_profiles(), profiles)
                self.assertEqual(writes, saved)
                self.assertEqual(marks, [])
                self.assertFalse(dispatch.cancel_requested)

            cancel_at = None
            count = 0
            events.clear()
            dispatch.run_script("BED_MESH_CALIBRATE PROFILE=recovered")
            self.assertEqual(count, 9)
            self.assertIsNotNone(mesh.get_mesh())
            self.assertIn("recovered", mesh.pmgr.get_profiles())
            self.assertEqual(mesh.pmgr.get_profiles()["existing"], profiles["existing"])
            self.assertFalse(session.multi_probe_pending) if self.profile.repo == "z_c5pro" else self.assertIsNone(session.hw_probe_session)
            self.assertEqual(sum(event[0] == "end" for event in events), 1)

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
