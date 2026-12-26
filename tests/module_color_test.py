"""Настоящие Python-модули цвета, IFS и датчиков доков."""
import importlib
import json
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, KlipperHost, MatrixCase
from dock_motion_model import DockMotionModel


class ModuleColorTest(MatrixCase):
    def runTest(self):
        if self.profile.repo == "z_ff5m":
            self.skipTest("У AD5M нет модуля zmod_color")
        _, cfg, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        host = KlipperHost(directory)
        module_path = (DEPS / self.profile.repo / ".shell" if self.new else directory / "extras")
        source = DEPS / self.profile.repo / ".shell/zmod_color.py"
        self.assertEqual((module_path / "zmod_color.py").read_bytes(), source.read_bytes())
        package = ModuleType("test_color_extras")
        package.__path__ = [str(module_path)]
        sys.modules[package.__name__] = package
        try:
            module = importlib.import_module(package.__name__ + ".zmod_color")
            with tempfile.TemporaryDirectory(dir=self.context.work) as path:
                work = Path(path)
                ad5x = self.profile.repo == "z_ad5x"
                if ad5x:
                    ffconfig = work / "Adventurer5M.json"
                    ffconfig.write_text(json.dumps({
                        "general": {"printerSerialNumber": "TEST", "lanCode": "TEST"},
                        "FFMInfo": {"channel": 2}}))
                    config_path = str(ffconfig)
                else:
                    (work / "general.json").write_text(json.dumps({"serialNumber": "TEST"}))
                    (work / "network.json").write_text(json.dumps({"lanModeCode": "TEST"}))
                    config_path = str(work) + "/"
                with patch.object(module, "FFCONFIG", config_path):
                    color = module.load_config(host.section(cfg, "zmod_color"))
                    host.objects["zmod_color"] = color
                    color.lang = self.lang
                    self.assertEqual(color.display, self.screen)
                    self.assertIn(color._handle_ready, host.handlers["klippy:ready"])
                    self.check_assignment(module, color)
                    if ad5x:
                        self.check_ad5x(host, module, color, work)
                        if not self.screen:
                            self.check_ifs(host, cfg, color, package, module_path, work)
                    else:
                        self.check_c5_filament_types(module, color, work)
                        self.check_c5(host, color)
                        if not self.screen:
                            self.check_dock_lifecycle(host, cfg, directory, color, work)
        finally:
            for name in tuple(sys.modules):
                if name == package.__name__ or name.startswith(package.__name__ + "."):
                    sys.modules.pop(name, None)

    def check_assignment(self, module, color):
        for value, rgb in (("#f00", (255, 0, 0)), ("112233", (17, 34, 51)),
                           ("#112233FF", (17, 34, 51)), ("not-color", None),
                           (None, None)):
            self.assertEqual(color._parse_hex_color(value), rgb)
        slots = [{"ID": "1", "HEX": "FF0000", "Material": "PETG"},
                 {"ID": "2", "HEX": "0000FF", "Material": "PLA"},
                 {"ID": "3", "HEX": "FF0000", "Material": "PLA"}]
        original = json.loads(json.dumps(slots))
        # Совпадение материала важнее совпадения цвета.
        color.file_colors = [(0, "#FF0000", "pla"), (1, "#0000FF", "PLA")]
        tools = [1, 1]
        flags = color.get_auto_tool_assignments(None, tools, slots, [], False)
        self.assertEqual(tools, [3, 2])
        self.assertEqual(flags, module.AUTO_ASSIGN_ANY_SUCCESS)
        self.assertEqual(slots, original)
        color.file_colors = [(0, "#FF0000", "PLA"), (1, "#FF0000", "PLA")]
        flags = color.get_auto_tool_assignments(None, tools, slots, [], False)
        self.assertEqual(tools, [3, 3])
        self.assertTrue(flags & module.AUTO_ASSIGN_DUPLICATE)
        tools = [2, 1]
        flags = color.get_auto_tool_assignments(None, tools, [], [], False)
        self.assertEqual(flags, module.AUTO_ASSIGN_MATERIAL_FAILURE | module.AUTO_ASSIGN_COLOR_FAILURE)
        self.assertEqual(tools, [2, 1])
        color.file_colors = [(0, "invalid", "PLA")]
        flags = color.get_auto_tool_assignments(None, tools, slots, [], False)
        self.assertTrue(flags & module.AUTO_ASSIGN_COLOR_FAILURE)
        self.assertEqual(tools, [2, 1])

    def command(self, host, name, **params):
        args = {k: str(v) for k, v in params.items()}
        line = " ".join([name] + [f"{k}={v}" for k, v in args.items()])
        command = host.gcode.GCodeCommand(host.dispatch, name, line, args, False)
        return host.dispatch.ready_gcode_handlers[name](command)

    def check_ad5x(self, host, module, color, work):
        calls = []
        for name in ("INSERT_PRUTOK_IFS", "END_CHANGE_FILAMENT", "SET_CURRENT_PRUTOK"):
            host.dispatch.register_command(name, lambda gcmd: calls.append(
                (gcmd.get_command(), gcmd.get_command_parameters())))
        host.dispatch._handle_ready()
        host.objects["save_variables"] = SimpleNamespace(allVariables={})
        variables = host.objects["save_variables"].allVariables
        self.assertEqual(color.get_allowed_tool_count(None), 4)
        variables["allowed_tool_count"] = 2
        self.assertEqual(color.get_allowed_tool_count(None), 4 if self.screen else 2)
        mapping = work / "file.json"
        mapping.write_text("[2, 3, 1, 4]")
        adc = SimpleNamespace(get_last_value=lambda: (10., 0.8))
        color.query_adc = SimpleNamespace(adc={"temperature_sensor filamentValue": adc})
        color.zmod_ifs = SimpleNamespace(set_cur_port=lambda port: None)
        with patch.object(module, "FILE_CONFIG", str(mapping)):
            color.ifs = False
            self.command(host, "_CHANGE_FILAMENT", CHANNEL=0, RESTORE=0)
            self.assertEqual(calls, [])
            color.ifs = True
            self.command(host, "_CHANGE_FILAMENT", CHANNEL=0, RESTORE=0)
            self.assertEqual(calls, [("END_CHANGE_FILAMENT", {})])
            calls.clear()
            variables["always_full_color_change"] = 1
            self.command(host, "_CHANGE_FILAMENT", CHANNEL=0, RESTORE=0)
            self.assertEqual(calls, [("INSERT_PRUTOK_IFS", {"PRUTOK": "2", "NEED_STOP": "0", "TRASH": "0"}),
                                     ("END_CHANGE_FILAMENT", {})])
            calls.clear()
            variables["always_full_color_change"] = 0
            self.command(host, "_CHANGE_FILAMENT", CHANNEL=1, RESTORE=0)
            self.assertEqual(calls[0], ("INSERT_PRUTOK_IFS", {"PRUTOK": "3", "NEED_STOP": "0", "TRASH": "0"}))
            self.assertEqual(calls[-1], ("END_CHANGE_FILAMENT", {}))
            calls.clear()
            adc.get_last_value = lambda: (10., 0.5)
            self.command(host, "_CHANGE_FILAMENT", CHANNEL=0, RESTORE=0)
            self.assertEqual(calls[0][1]["PRUTOK"], "2")
            calls.clear()
            with self.assertRaisesRegex(host.command_error, r"CHANNEL 4 is out of range"):
                self.command(host, "_CHANGE_FILAMENT", CHANNEL=4, RESTORE=0)
            self.assertEqual(calls, [])
        # Реальный парсер G-code; миниатюры и комментарии не расходуют лимит.
        color.virtual_sd = SimpleNamespace(sdcard_dirname=str(work))
        color.zmod = SimpleNamespace(_throttle_reset=lambda: None, _throttle=lambda: None)
        (work / "test.gcode").write_text("; thumbnail\n" * 3100 + "T3\n")
        color.find_t_code("test.gcode")
        self.assertEqual(calls[-1], ("SET_CURRENT_PRUTOK", {"CHANNEL": "3"}))
        for value, expected in ((0.2, True), (0.5, False), (0.72, True), (0.9, True)):
            adc.get_last_value = lambda value=value: (10., value)
            self.assertEqual(color.get_extruder_sensor(), expected)

    def check_ifs(self, host, cfg, color, package, module_path, work):
        module = importlib.import_module(package.__name__ + ".zmod_ifs")
        self.assertEqual((module_path / "zmod_ifs.py").read_bytes(),
                         (DEPS / "z_ad5x/.shell/zmod_ifs.py").read_bytes())
        # Команды подачи прежде были аппаратной границей для color.
        for name in ("INSERT_PRUTOK_IFS", "SET_CURRENT_PRUTOK"):
            host.dispatch.register_command(name, None)
        with patch.object(module, "FFCONFIG", str(work / "Adventurer5M.json")), \
                patch.object(module, "FILE_CONFIG", str(work / "file.json")):
            ifs = module.load_config(host.section(cfg, "zmod_ifs"))
            host.objects["zmod_ifs"] = ifs
            color.zmod_ifs = ifs
            self.assertFalse(ifs.sensor_thread.is_alive())
            self.assertFalse(ifs.get_status(0)["available"])
            data = ifs.ifs_data
            raw = (f"FFS_state: {module.FFS_STATUS_READY} silk_state: 10 chan: 2 "
                   "ffs_channels_insert: 8 stall_state: 2 channel_count: 4")
            data.update_from_string(raw)
            self.assertEqual(data.get_values()["Ports"], [False, True, False, True])
            self.assertTrue(data.get_values()["NeedInsert"])
            self.assertEqual(data.get_values()["Insert"], 4)
            self.assertTrue(data.get_stall(2))
            self.assertFalse(data.get_stall(1))
            data.set_cur_port(1)
            data.update_from_string(raw)
            self.assertFalse(data.get_stall(0))
            self.assertFalse(data.get_values()["NeedInsert"])
            data.set_cur_port(2)
            data.update_from_string(raw)
            self.assertTrue(data.get_stall(0))
            data.update_from_string(None)
            self.assertEqual(data.get_values()["RawData"], raw)
            self.assertFalse(ifs.get_port(2))
            ifs.ifs = True
            self.assertTrue(ifs.get_port(2))
            self.assertFalse(ifs.get_port(0))
            self.assertFalse(ifs.get_port(5))
            status = ifs.get_status(0)
            self.assertEqual(status["Chan"], 2)
            self.assertEqual(status["Ports"], [False, True, False, True])
            status["Ports"][1] = False
            self.assertTrue(ifs.get_port(2))
            ifs.query_adc = color.query_adc
            ifs.query_adc.adc["temperature_sensor filamentValue"].get_last_value = lambda: (10., 0.8)
            calls = []
            with patch.object(host.dispatch, "run_script_from_command", side_effect=calls.append):
                self.command(host, "SET_CURRENT_PRUTOK", CHANNEL=0)
                self.assertEqual(calls, ["SDCARD_SET_CHANNEL CHANNEL=0", "SDCARD_ENABLE_FFM ENABLE=1"])
                calls.clear()
                self.command(host, "SET_CURRENT_PRUTOK", CHANNEL=1)
                self.assertEqual(calls, ["_A_CHANGE_FILAMENT CHANNEL=1 RESTORE_POSITION=0 RESTORE_TEMP=0",
                                         "SDCARD_ENABLE_FFM ENABLE=1"])
                calls.clear()
                ifs.ifs = False
                self.command(host, "SET_CURRENT_PRUTOK", CHANNEL=0)
                self.assertEqual(calls, ["_IFS_OFF"])
            data.update_color_limit(6)
            self.assertEqual(data.get_values()["Ports"], [False, True, False, True, False, False])
            data.update_color_limit(1)
            self.assertEqual(data.get_values()["Ports"], [False])
            self.assertEqual(data.get_values()["Chan"], 0)

    def check_c5_filament_types(self, module, color, work):
        # Независимый от temp_defaults порядок индексов родного firmwareExe.
        materials = (
            "PLA", "PETG", "PLA-CF", "PETG-CF", "ABS", "ASA", "SILK", "PET-CF",
            "PAHT-CF", "S-PAHT", "S-MULTI", "PA-CF", "HIPS", "PVA", "TPU-90A",
            "TPU-95A", "TPU-64D", "BVOH", "ASA-CF", "ASA-GF", "ABS-GF",
            "PPA-CF", "PPS-CF",
        )
        self.assertEqual(tuple(color.valid_types[:len(materials)]), materials)
        filament = work / "filament.json"
        backup = work / "filament.backup.json"
        with patch.object(module, "FILAMENT_BACKUP", str(backup)), \
                patch.object(module, "TYPECONFIG", str(work / "filament_types.json")), \
                patch.object(color, "COLOR_MAPPING", {"ffffff": "White", "161616": "Black"}, create=True), \
                patch.object(color, "_check_lanes"), patch.object(color, "_publish_lanes"):
            for index, material in enumerate(materials):
                with self.subTest(index=index, material=material):
                    indices = [(index + slot) % len(materials) for slot in range(4)]
                    data = {f"ex{slot}_filament_type": value for slot, value in enumerate(indices)}
                    data.update({f"ex{slot}_filament_color": 0 for slot in range(4)})
                    filament.write_text(json.dumps(data) + "\n/* Native configuration */")
                    color._filament_json_mtime = None
                    expected = [materials[value] for value in indices]
                    self.assertEqual([slot["Material"] for slot in color.get_status(0)["slots"]], expected)
                    status, detail = color.get_printer_data_detail()
                    self.assertEqual(status, 200)
                    self.assertEqual([slot["Material"] for slot in color.parse_printer_response(detail)], expected)
                    if not self.screen:
                        # Запись выполняется штатным файловым API только без родного экрана.
                        slot = (index + 1) % 4
                        status, result = color.set_printer_data_detail(slot + 1, material, "#161616")
                        self.assertEqual(status, 200, result)
                        data[f"ex{slot}_filament_type"] = index
                        data[f"ex{slot}_filament_color"] = 1
                        self.assertEqual(json.loads(filament.read_text().split("/*", 1)[0]), data)
                        color._filament_json_mtime = None
                        expected[slot] = material
                        self.assertEqual([item["Material"] for item in color.get_status(0)["slots"]], expected)
            # Родной экран использует 999 для отсутствующего типа.
            filament.write_text(json.dumps({f"ex{i}_filament_type": value
                                            for i, value in enumerate((999, -1, 1000, "11"))}))
            color._filament_json_mtime = None
            self.assertEqual([slot["Material"] for slot in color.get_status(0)["slots"]], ["PLA"] * 4)
            if not self.screen:
                backup.write_text(json.dumps({"ex0_filament_type": 17}))
                color._filament_json_mtime = None
                self.assertEqual(color.get_status(0)["slots"][0]["Material"], "BVOH")
                status, _ = color.set_printer_data_detail(1, "PA-CF", "#161616")
                self.assertIsNone(status)
                backup.unlink()
            for material, temperatures in (
                ("PAHT-CF", (280, 310, 180)), ("BVOH", (210, 240, 110)),
                ("ASA-CF", (290, 320, 190)), ("ASA-GF", (250, 280, 150)),
                ("ABS-GF", (250, 280, 150)), ("PPA-CF", (290, 320, 190)),
                ("PPS-CF", (290, 320, 190)),
            ):
                with self.subTest(material=material):
                    profile = color.get_filament_config(material)
                    self.assertEqual(tuple(profile[key] for key in ("temp", "temp_manual", "temp_wait")),
                                     temperatures)
        filament.unlink()
        color._filament_json_mtime = None

    def check_c5(self, host, color):
        home, grab = ["PRESSED"] * 4, ["RELEASED"] * 4
        color.home_objs = [SimpleNamespace(get_status=lambda _, i=i: {"state": home[i]})
                           for i in range(4)]
        color.grab_objs = [SimpleNamespace(get_status=lambda _, i=i: {"state": grab[i]})
                           for i in range(4)]
        color.toolhead = SimpleNamespace(get_status=lambda _: {"homed_axes": "xyz"})
        # Ни одна проверка отказа не должна отправить команду движения.
        calls = []
        with patch.object(host.dispatch, "run_script_from_command", side_effect=calls.append):
            self.assertEqual(color.get_status(0)["active_tool_id"], -1)
            self.command(host, "_T_OUT")
            for t in range(4):
                home[:] = ["PRESSED"] * 4
                grab[:] = ["RELEASED"] * 4
                home[t], grab[t] = "RELEASED", "PRESSED"
                self.assertEqual(color.get_status(0)["active_tool_id"], t)
                self.command(host, "_T_IN", T=t)
                busy = ("Каретка занята" if self.lang == "ru" else "Carriage is busy")
                with self.assertRaisesRegex(host.command_error, busy):
                    self.command(host, "_T_IN", T=(t + 1) % 4, SILENT=0)
            for tool in (-1, 4):
                with self.assertRaisesRegex(host.command_error, "must be between 0 and 3"):
                    self.command(host, "_T_IN", T=tool)
            # Рассинхрон двух датчиков не должен допускать парковку.
            home[:] = ["RELEASED", "PRESSED", "PRESSED", "PRESSED"]
            grab[:] = ["RELEASED", "PRESSED", "RELEASED", "RELEASED"]
            self.assertEqual(color.get_status(0)["active_tool_id"], -2)
            reason = "Ошибка датчиков при выгрузке" if self.lang == "ru" else "Sensor error during unload"
            with self.assertRaisesRegex(host.command_error, reason):
                self.command(host, "_T_OUT")
            home[:] = ["RELEASED", "RELEASED", "PRESSED", "PRESSED"]
            grab[:] = ["PRESSED", "PRESSED", "RELEASED", "RELEASED"]
            self.assertEqual(color.get_status(0)["active_tool_id"], -2)
            with self.assertRaisesRegex(host.command_error, reason):
                self.command(host, "_T_OUT")
            self.assertEqual(calls, [])
        # Допустимое перекрытие датчиков при посадке в док.
        home[:] = ["PRESSED"] * 4
        grab[:] = ["PRESSED", "RELEASED", "RELEASED", "RELEASED"]
        command = host.gcode.GCodeCommand(host.dispatch, "_T_OUT", "_T_OUT", {}, False)
        self.assertTrue(color._check_dock_seated(command, 0))
        home[0] = "RELEASED"
        self.assertFalse(color._check_dock_seated(command, 0))
        home[2] = "RELEASED"
        reason = "Ошибка датчиков T2" if self.lang == "ru" else "Tool T2 sensor error"
        with self.assertRaisesRegex(host.command_error, reason):
            color._check_dock_seated(command, 0)

    def check_dock_lifecycle(self, host, cfg, directory, color, work):
        # Калибровочные данные тестового принтера; координаты доков различны.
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

        # Реальный макрос быстрого offset и его штатный обработчик.
        # Остальные макросы остаются в отдельных цепочках toolchange_state.
        selected = deepcopy(cfg)
        for section in selected.sections():
            if section not in ("printer", "gcode_move", "gcode_macro _SET_GCODE_OFFSET_FAST",
                               "gcode_macro SET_GCODE_OFFSET"):
                selected.remove_section(section)
        host.load_macros(selected)
        host.rendered = self.rendered
        host.chained = self.chained
        host.status["toolhead"] = {}
        m = SimpleNamespace(host=host, config=cfg, printer=host.status)
        model = DockMotionModel(m, directory, docks)
        move = model.gcode_move
        color.toolhead = model
        color.gcode_move = move
        color.macro_obj = None
        color.home_objs = [SimpleNamespace(get_status=lambda _, i=i: {"state": model.home[i]})
                           for i in range(4)]
        color.grab_objs = [SimpleNamespace(get_status=lambda _, i=i: {"state": model.grab[i]})
                           for i in range(4)]
        color.retry = 2
        host.is_shutdown = lambda: False
        dispatch = host.dispatch
        for name in ("MOTOR_GRAB", "MOTOR_GRAB2", "MOTOR_RELEASE", "MOTOR_STOP"):
            dispatch.register_command(name, model.motor)
        dispatch.register_command("M400", lambda gcmd: None)
        dispatch.register_command("SET_VELOCITY_LIMIT", lambda gcmd: model.status.update(
            max_accel=gcmd.get_float("ACCEL")))
        host.execute("G90\nG92 E7\nG91\nM83")
        self.assertEqual(color.get_status(0)["active_tool_id"], -1)

        # Первый захват не удался: реальная логика должна отпустить защёлку
        # и повторить, а следующие инструменты автоматически парковать.
        model.fail_grab = 1
        for tool in range(4):
            host.execute(f"_T_IN T={tool}")
            self.assertEqual(color.get_status(0)["active_tool_id"], tool)
            self.assertEqual(model.latched, tool)
            self.assertEqual(model.home.count("RELEASED"), 1)
            self.assertEqual(model.grab.count("PRESSED"), 1)
            self.assertFalse(move.get_status()["absolute_coordinates"])
            self.assertFalse(move.get_status()["absolute_extrude"])
            self.assertAlmostEqual(move.get_status()["gcode_position"][3], 7.)
            self.assertAlmostEqual(move.get_status()["homing_origin"][2], color.plate_z,
                                   places=3)
            self.assertEqual(model.status["max_accel"], color.t_end_accel)
            # Повторный выбор уже установленной головы не должен двигать её.
            events, moves = len(model.events), len(model.moves)
            host.execute(f"_T_IN T={tool}")
            self.assertEqual((len(model.events), len(model.moves)), (events, moves))
        self.assertEqual(model.events,
                         [("grab", 0), ("release", 0), ("grab", 0),
                          ("release", 0), ("grab", 1), ("release", 1),
                          ("grab", 2), ("release", 2), ("grab", 3)])
        host.execute("_T_OUT NO_Z=0")
        self.assertEqual(color.get_status(0)["active_tool_id"], -1)
        self.assertIsNone(model.latched)
        self.assertEqual(model.home, ["PRESSED"] * 4)
        self.assertEqual(model.grab, ["RELEASED"] * 4)
        self.assertAlmostEqual(move.get_status()["homing_origin"][2], 0.)

        # Датчик после открытия защёлки неисправен. Повторять выгрузку
        # или брать другую голову при неопределённом состоянии нельзя.
        host.execute("_T_IN T=0")
        model.fail_release = True
        events = len(model.events)
        reason = "Ошибка T_OUT" if self.lang == "ru" else "T_OUT error"
        with self.assertRaisesRegex(host.command_error, reason):
            self.command(host, "_T_OUT")
        self.assertEqual(model.events[events:], [("release", 0)])
        self.assertEqual(color.get_status(0)["active_tool_id"], -2)
        self.assertFalse(move.get_status()["absolute_coordinates"])
        self.assertEqual(model.status["max_accel"], color.t_end_accel)
        events, moves = len(model.events), len(model.moves)
        reason = "Каретка занята" if self.lang == "ru" else "Carriage is busy"
        with self.assertRaisesRegex(host.command_error, reason):
            self.command(host, "_T_IN", T=1, SILENT=0)
        self.assertEqual((len(model.events), len(model.moves)), (events, moves))
