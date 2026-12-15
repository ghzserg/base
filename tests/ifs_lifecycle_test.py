"""Сквозная смена прутка AD5X с реальными zmod_color и zmod_ifs."""
import importlib
import json
import logging
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, MatrixCase
from motion_model import MotionModel
from printer_boot import PrinterClock


class IfsLifecycleTest(MatrixCase):
    SCENARIOS = (
        ("different", {"use_trash_on_print": 1}),
        ("same", {"use_trash_on_print": 1}),
        ("forced", {"use_trash_on_print": 1, "always_full_color_change": 1}),
        ("unload_stuck", {"use_trash_on_print": 1}),
    )

    def runTest(self):
        if self.profile.repo != "z_ad5x" or self.screen:
            self.skipTest("Механизм IFS Z-Mod используется на AD5X без родного экрана")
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
        p["print_stats"].update(state="printing", info={"current_layer": 3})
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
        adc = SimpleNamespace(get_last_value=lambda: (10., .8 if present else .5))
        color.query_adc = ifs.query_adc = SimpleNamespace(
            adc={"temperature_sensor filamentValue": adc})
        uart = []
        calls = []
        responses = []
        dispatch.register_output_handler(responses.append)

        def exchange(command, **kwargs):
            nonlocal present, physical_channel
            uart.append(command)
            if command == "F13":
                return (f"FFS_state: {ifs_module.FFS_STATUS_READY} silk_state: 15 "
                        f"chan: {physical_channel} "
                        "ffs_channels_insert: 15 stall_state: 0 channel_count: 4")
            if command.startswith("F11 "):
                if self.scenario != "unload_stuck":
                    present = False
            elif command.startswith("F10 "):
                physical_channel = int(command.split()[1][1:])
                present = True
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
        if self.scenario == "unload_stuck":
            # Обработанная ошибка IFS логируется диспетчером на каждом уровне
            # вложенных команд. Не разрешаем посторонние ошибки стенда.
            reason = "Не удалось извлечь пруток из экструдера" if self.lang == "ru" else "Failed to extract filament from extruder"
            with self.assertLogs(level=logging.WARNING) as log:
                host.execute(command)
            for record in log.records:
                self.assertEqual(record.getMessage().strip(), reason)
            self.assertTrue(any(reason in response for response in responses))
            self.assertEqual(p["print_stats"]["state"], "paused")
            self.assertIn(("SEND_PAUSE", {}), calls)
            self.assertNotIn("END_CHANGE_FILAMENT", host.chained)
            self.assertFalse(any(cmd.startswith("F10 ") for cmd in uart))
            self.assertIn("F112", uart)
            self.assertIn("F18", uart)
            self.assertEqual(json.loads(native.read_text())["FFMInfo"]["channel"], 2)
            self.assertFalse(any(name == "SDCARD_CLEAR_REFUELLING" for name, _ in calls))
            return

        host.execute(command)
        self.assertIn("END_CHANGE_FILAMENT", host.chained)
        self.assertIn("_RESTORE_POSITION_AFTER_FILAMENT_CHANGE", host.chained)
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
            self.assertIn("_CLEAR_REZINA", host.chained)
            self.assertIn("_SBROS_TRASH_DAVIM", host.chained)
            self.assertTrue(any(cmd.startswith("F11 C2 ") for cmd in uart))
            self.assertTrue(any(cmd.startswith(f"F10 C{spool} ") for cmd in uart))
            self.assertIn(f"F23 C{spool}", uart)
        self.assertEqual(p["extruder"]["target"], 210.)
        self.assertAlmostEqual(p["fan_generic fanM106"]["speed"], .5)
        self.assertTrue(all(sensor["enabled"] for sensor in sensors.values()))
        self.assertEqual(p["toolhead"]["max_accel"], 5000.)
        self.assertEqual(p["toolhead"]["max_velocity"], 300.)
        self.assertEqual(p["toolhead"]["square_corner_velocity"], 5.)
        self.assertEqual(p["gcode_macro _RESTORE_MOTION_LIMITS"]["saved"], 0)
        self.assertEqual(p["gcode_macro END_CHANGE_FILAMENT"]["last_data"],
                         {"restore_position": 0, "restore_temp": 0,
                          "temp": 0, "fan_speed": 0, "channel": 99})
        self.assertEqual(sum(name == "SDCARD_CLEAR_REFUELLING" for name, _ in calls), 1)
        channels = [int(args["CHANNEL"]) for name, args in calls if name == "SDCARD_SET_CHANNEL"]
        self.assertTrue(channels)
        self.assertTrue(all(channel == target for channel in channels))
        for value, expected in zip(model.position[:3], initial[:3]):
            self.assertAlmostEqual(value, expected)
        after = model.gcode_move.get_status()
        for key in ("absolute_coordinates", "absolute_extrude", "homing_origin"):
            self.assertEqual(after[key], before[key], key)
        for key in ("speed", "speed_factor", "extrude_factor"):
            self.assertAlmostEqual(after[key], before[key], msg=key)
        self.assertAlmostEqual(after["gcode_position"][3], 7.)
