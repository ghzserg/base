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

from harness import DEPS, MatrixCase
from historical_test import ContractViolation, Mutation, mutate_config
from motion_model import MotionModel
from printer_boot import PrinterClock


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
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        module_path = DEPS / "z_ad5x/.shell" if self.new else directory / "extras"
        for name in ("zmod_color.py", "zmod_ifs.py"):
            self.assertEqual((module_path / name).read_bytes(),
                             (DEPS / "z_ad5x/.shell" / name).read_bytes())
        package = ModuleType("test_ifs_lifecycle_extras")
        package.__path__ = [str(module_path)]
        sys.modules[package.__name__] = package
        try:
            color_module = importlib.import_module(package.__name__ + ".zmod_color")
            ifs_module = importlib.import_module(package.__name__ + ".zmod_ifs")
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
                                       TYPECONFIG=str(material)):
                    self.check_lifecycle(m, directory, color_module, ifs_module, native)
        finally:
            for name in tuple(sys.modules):
                if name == package.__name__ or name.startswith(package.__name__ + "."):
                    sys.modules.pop(name, None)

    def check_lifecycle(self, m, directory, color_module, ifs_module, native):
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
                if self.scenario != "unload_stuck":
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

        def hardware(gcmd):
            name = gcmd.get_command()
            args = gcmd.get_command_parameters()
            calls.append((name, args))
            if name in ("M104", "SET_HEATER_TEMPERATURE"):
                temp = gcmd.get_float("S" if name == "M104" else "TARGET")
                p["extruder"].update(target=temp, temperature=temp, can_extrude=temp >= 170)
            elif name == "TEMPERATURE_WAIT":
                self.assertEqual(gcmd.get("SENSOR"), "extruder")
                self.assertGreaterEqual(p["extruder"]["temperature"], gcmd.get_float("MINIMUM"))
                self.assertLessEqual(p["extruder"]["temperature"], gcmd.get_float("MAXIMUM"))
            elif name == "_SET_FAN_SPEED":
                self.assertEqual(gcmd.get("FAN"), "fanM106")
                p["fan_generic fanM106"]["speed"] = gcmd.get_float("SPEED")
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
        for name in ("M400", "RESPOND", "M104", "G4", "SET_HEATER_TEMPERATURE",
                     "TEMPERATURE_WAIT", "_SET_FILAMENT_SENSOR", "SET_VELOCITY_LIMIT",
                     "SDCARD_SET_CHANNEL", "SDCARD_CLEAR_REFUELLING", "SDCARD_ENABLE_FFM",
                     "IFS_MOTION_ON", "IFS_SWITCH_ON", "PAUSE"):
            if name in dispatch.ready_gcode_handlers:
                dispatch.register_command(name, None)
            dispatch.register_command(name, hardware)
        dispatch.register_command("SET_FAN_SPEED", hardware)
        for callback in host.handlers["klippy:connect"]:
            if getattr(callback.__self__, "alias", None) == "SET_FAN_SPEED":
                callback()
        host.objects["pause_resume"] = SimpleNamespace(
            send_pause_command=lambda: calls.append(("SEND_PAUSE", {})))
        host.execute("G90\nM83\nG92 E7\nG1 F1200")
        before = model.gcode_move.get_status()
        calls.clear()
        uart.clear()
        responses.clear()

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
