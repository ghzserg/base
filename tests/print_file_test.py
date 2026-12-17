"""Реальные файлы G-code и 3MF: сканирование, выбор платы и контроль целостности."""
from contextlib import nullcontext
import hashlib
import importlib
import sys
from types import ModuleType
from unittest.mock import patch
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_source
from printer_boot import PrinterClock


FILE_MUTATIONS = (
    Mutation("file_3mf_stale_mark", "следующий выбор VirtualSD", "metascan",
             "AD5X", False, "zmod.py",
             'if self.printer.lookup_object("save_variables").allVariables.get("check_md5") == 2:',
             "if False:", "file.metascan"),
    Mutation("file_3mf_no_mark", "первичный запуск 3MF", "metascan",
             "AD5X", False, "zmod.py",
             '                    self.gcode.run_script_from_command("SAVE_VARIABLE VARIABLE=check_md5 VALUE=2")',
             "                    pass", "file.metascan"),
    Mutation("file_3mf_mark_before_sd", "порядок запуска VirtualSD", "metascan",
             "C5-Pro", False, "zmod.py",
             '                    self.gcode.run_script_from_command(script)\n                    self.gcode.run_script_from_command("SAVE_VARIABLE VARIABLE=check_md5 VALUE=2")',
             '                    self.gcode.run_script_from_command("SAVE_VARIABLE VARIABLE=check_md5 VALUE=2")\n                    self.gcode.run_script_from_command(script)', "file.metascan"),
    Mutation("file_3mf_no_clear", "устаревший check_md5", "metascan",
             "AD5M-switch", False, "zmod.py",
             '                    self.gcode.run_script_from_command("SAVE_VARIABLE VARIABLE=check_md5 VALUE=0")\n                    self.gcode.run_script_from_command(script)',
             '                    self.gcode.run_script_from_command(script)', "file.metascan"),
    Mutation("file_ignore_header", "искусственная / FAST KAMP", "header",
             "AD5X", False, "zmod.py",
             "if self._set_kamp_from_header(f.buffer):", "if False:", "file.header"),
    Mutation("file_ignore_md5", "искусственная / 3MF MD5", "corrupt",
             "C5-Pro", False, "zmod.py",
             "if expected_md5 and current_md5 != expected_md5:", "if False:", "file.corrupt"),
    Mutation("file_wrong_plate_colors", "искусственная / цвета платы", "archive",
             "AD5X", False, "zmod.py",
             "if idx == plate:", "if True:", "file.archive"),
    Mutation("color_ignore_material", "искусственная / материал", "colors",
             "AD5X", False, "zmod_color.py",
             "if (slot['Material'].casefold() == file_color[2].casefold()):", "if True:", "file.colors"),
    Mutation("color_choose_farthest", "искусственная / цвет", "colors",
             "C5-Pro", False, "zmod_color.py",
             "if this_color_difference < closest_slot_difference:", "if closest_slot is None:", "file.colors"),
)


class PrintFileTest(MatrixCase):
    def runTest(self):
        for check in ("header", "scan", "archive", "corrupt", "colors", "metascan"):
            self.run_contract(check)

    def run_contract(self, check, mutation=None):
        if check == "colors" and self.profile.repo == "z_ff5m":
            return
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        source = DEPS / self.profile.repo / ".shell/zmod.py"
        module_path = source.parent if self.new else directory / "extras"
        self.assertEqual((module_path / "zmod.py").read_bytes(), source.read_bytes())
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            if mutation and mutation.section == "zmod.py":
                (work / "zmod.py").write_text(mutate_source(source.read_text(), mutation))
                module_path = work
            module = load_module(module_path, "zmod.py")
            # Изолируем только регистрацию команд и реактор, не алгоритмы обработки.
            mod = module.zmod.__new__(module.zmod)
            mod.lang = self.lang
            mod.ad5x = self.profile.repo == "z_ad5x"
            mod.c5pro = self.profile.repo == "z_c5pro"
            mod.ff5m = not (mod.ad5x or mod.c5pro)
            mod.sdcard_dirname = str(work)
            mod._metascan_pending = None
            mod.reactor = PrinterClock()
            calls = []
            mod.gcode = SimpleNamespace(run_script_from_command=calls.append, error=ValueError)

            def command(**params):
                return SimpleNamespace(get=lambda k, d=None: params.get(k, d),
                                       get_int=lambda k, d=None: params.get(k, d),
                                       respond_raw=lambda msg: None, error=ValueError)

            def require(actual, expected):
                if actual != expected:
                    raise ContractViolation("file." + check, f"{actual!r} вместо {expected!r}")

            def bounds(x0, y0, x1, y1, origin):
                return (f"_SET_FAST_KAMP X_START={x0:.4f} Y_START={y0:.4f} "
                        f"X_END={x1:.4f} Y_END={y1:.4f} FROM={origin}")

            if check == "metascan":
                save = SimpleNamespace(allVariables={"check_md5": 1})
                mod.printer = SimpleNamespace(command_error=ValueError,
                                              lookup_object=lambda name: save)
                mod._check_print_idle = lambda: None
                callbacks = []
                messages = []
                mod.reactor = SimpleNamespace(register_async_callback=callbacks.append)
                mod.gcode.get_mutex = nullcontext
                mod.gcode.respond_raw = mod.gcode.respond_info = messages.append
                script = 'SDCARD_PRINT_FILE FILENAME="3mf_print/model.gcode"'

                for failure in (None, "reset", "start", "mark"):
                    calls.clear()
                    messages.clear()
                    save.allVariables["check_md5"] = 1

                    def run(command):
                        calls.append(command)
                        if command == script:
                            require(save.allVariables["check_md5"], 0)
                            if failure == "start":
                                raise ValueError("start")
                            return
                        value = int(command.rsplit("=", 1)[1])
                        if failure == ("reset" if value == 0 else "mark"):
                            raise ValueError(failure)
                        save.allVariables["check_md5"] = value

                    mod.gcode.run_script_from_command = run
                    with patch.object(module, "urlopen", return_value=nullcontext()), \
                            patch.object(module.threading, "Thread",
                                         side_effect=lambda target, daemon: SimpleNamespace(start=target)):
                        mod.update_metadata_async("3mf_print/model.gcode", script)
                    require(calls, [])
                    callbacks.pop()(0)
                    expected = ["SAVE_VARIABLE VARIABLE=check_md5 VALUE=0"]
                    if failure != "reset":
                        expected.append(script)
                    if failure not in ("reset", "start"):
                        expected.append("SAVE_VARIABLE VARIABLE=check_md5 VALUE=2")
                    require(calls, expected)
                    require(save.allVariables["check_md5"], 2 if failure is None else 1 if failure == "reset" else 0)
                    require(mod._metascan_pending, None)
                    if failure is not None:
                        require(any(failure in msg for msg in messages), True)
                # VirtualSD сбрасывает только отметку предыдущей распаковки,
                # обычная предварительная проверка ещё относится к новому файлу.
                for flag in (0, 1, 2):
                    save.allVariables["check_md5"] = flag
                    mod._reset_md5()
                    require(save.allVariables["check_md5"], 0 if flag == 2 else flag)
                return

            if check in ("header", "scan"):
                name = "model.gcode"
                body = ("EXCLUDE_OBJECT_DEFINE NAME=one POLYGON=[[20,20],[30,20],[30,30]]\n"
                        ";LAYER_CHANGE\nG1 X10 Y15\nG1 X40 Y45\n"
                        + "; thumbnail\n" * 3100
                        + "G1 X50 Y55\n;LAYER_CHANGE\nG1 X90 Y90\n")
                header = "; ZMOD_BOUNDS 12 13 32 33\n" if check == "header" else "; ZMOD_BOUNDS 90 90 10 10\n"
                (work / name).write_text(header + body)
                mod.cmd_ZEXCLUDE(command(FILENAME=name, FAST=1, SCAN_FIRST=1))
                expected = bounds(12, 13, 32, 33, "ZMOD_BOUNDS") if check == "header" else bounds(10, 15, 50, 55, "ZEXCLUDE")
                require(calls, [expected])
                if check == "scan":
                    calls.clear()
                    mod.cmd_ZEXCLUDE(command(FILENAME=name, FAST=0, SCAN_FIRST=0))
                    require(calls, ["EXCLUDE_OBJECT_DEFINE RESET=1", body.splitlines()[0] + "\n",
                                    bounds(20, 20, 30, 30, "ZEXCLUDE")])
                    calls.clear()
                    (work / name).write_text("; empty\n")
                    mod.cmd_ZEXCLUDE(command(FILENAME=name, FAST=1, SCAN_FIRST=1))
                    require(calls, ["_RESET_FAST_KAMP FROM=ZEXCLUDE"])
                return

            name = "nested/model.gcode.3mf"
            (work / "nested").mkdir()
            payload = b"; ZMOD_BOUNDS 10 11 30 31\nG1 X20 Y20\n" + b"; data\n" * 3000
            digest = hashlib.md5(payload).hexdigest()
            with ZipFile(work / name, "w", ZIP_DEFLATED) as archive:
                archive.writestr("Metadata/plate_1.gcode", b"G1 X1 Y1\n")
                archive.writestr("Metadata/plate_3.gcode", payload)
                archive.writestr("Metadata/plate_3.gcode.md5", "0" * 32 if check == "corrupt" else digest)
                archive.writestr("Metadata/plate_3.json", json.dumps({
                    "first_layer_print_min": [15, 16], "first_layer_print_max": [35, 36],
                    "bbox_all": [1, 2, 80, 90]}))
                archive.writestr("Metadata/slice_info.config",
                    '<config><plate><metadata key="index" value="1"/>'
                    '<filament id="1" color="#FFFFFF" type="PETG"/></plate>'
                    '<plate><metadata key="index" value="3"/>'
                    '<filament id="2" color="#0000FF" type="PLA"/>'
                    '<filament id="1" color="#FF0000" type="PLA"/></plate></config>')
            target = work / "3mf_print/nested/model_3.gcode"
            cmd = command(FILENAME=name, PLATE=3)
            if check == "corrupt":
                try:
                    mod._extract_3mf_gcode(name, cmd)
                except ValueError as error:
                    self.assertIn("MD5", str(error))
                else:
                    raise ContractViolation("file.corrupt", "Повреждённая плата принята")
                require(target.exists(), False)
                require(calls, [])
                return
            if check == "colors":
                self.check_colors(mod, command, work, name, directory, mutation, require)
                return
            require(mod.get_plates(name), [1, 3])
            require(mod.get_plate(command(PLATE=2), name), 3)
            require(mod.get_plate(command(PLATE=4), name), 1)
            require(mod.get_colors(name, 3), [(0, "#FF0000", "PLA"), (1, "#0000FF", "PLA")])
            require(mod._extract_3mf_gcode(name, cmd), "3mf_print/nested/model_3.gcode")
            require(target.read_bytes(), payload)
            require(calls, [bounds(15, 16, 35, 36, "ZEXCLUDE_MF")])
            self.assertRaises(ValueError, mod._3mf_path, "../outside.3mf")

    def check_colors(self, mod, command, work, name, directory, mutation, require):
        source = DEPS / self.profile.repo / ".shell/zmod_color.py"
        module_path = source.parent if self.new else directory / "extras"
        self.assertEqual((module_path / "zmod_color.py").read_bytes(), source.read_bytes())
        package = ModuleType("test_file_color_extras")
        package.__path__ = [str(module_path)]
        if mutation:
            (work / "zmod_color.py").write_text(mutate_source(source.read_text(), mutation))
            package.__path__.insert(0, str(work))
        sys.modules[package.__name__] = package
        try:
            module = importlib.import_module(package.__name__ + ".zmod_color")
            color = module.zmod_color.__new__(module.zmod_color)
            color.lang = self.lang
            color.zmod = mod
            color.save_variables = SimpleNamespace(allVariables={"scan_file_colors": 1})
            color.printer = SimpleNamespace(lookup_object=lambda *args: color.save_variables)
            color._t = lambda key, *args: key
            slots = [{"ID": "1", "HEX": "FF0000", "Material": "PETG"},
                     {"ID": "2", "HEX": "0000FF", "Material": "PLA"},
                     {"ID": "3", "HEX": "FF0000", "Material": "PLA"},
                     {"ID": "4", "HEX": "FFFFFF", "Material": "PETG"}]
            original = json.loads(json.dumps(slots))

            def assign(filename, plate, expected, mapping):
                found, color.file_colors, plates = color.get_used_colors(
                    command(FILENAME=filename, AUTO_ASSIGN=1), plate)
                require(found, True)
                require(color.file_colors, expected)
                tools = [1, 1, 4, 4]
                flags = color.get_auto_tool_assignments(None, tools, slots, [], False)
                require(tools, mapping)
                require(flags, module.AUTO_ASSIGN_ANY_SUCCESS)
                require(slots, original)
                require(plates, [1, 3] if filename.endswith(".3mf") else [1])

            assign(name, 3, [(0, "#FF0000", "PLA"), (1, "#0000FF", "PLA")], [3, 2, 4, 4])
            assign(name, 1, [(0, "#FFFFFF", "PETG")], [4, 1, 4, 4])
            # Подменяем только абсолютный путь принтера, читаем настоящий файл.
            real_open = open
            def local_open(path, *args, **kwargs):
                prefix = "/usr/data/gcodes/"
                if str(path).startswith(prefix):
                    path = work / str(path)[len(prefix):]
                return real_open(path, *args, **kwargs)

            with patch.object(module, "open", local_open, create=True):
                (work / "colors.gcode").write_text(
                    "; filament_colour = #ff0000;#0000ff;#ffffff\n"
                    "; filament_type = PLA;PLA;PETG\n"
                    + "; thumbnail\n" * 3100 + "T0\nT1\nT0\n")
                assign("colors.gcode", 1, [(0, "#ff0000", "pla"), (1, "#0000ff", "pla")], [3, 2, 4, 4])
                (work / "colors.gcode").write_text(
                    "; zmod_color_data = 2|#ff0000,#0000ff,#ffffff|pla,pla,petg\nT0\n")
                assign("colors.gcode", 1, [(2, "#ffffff", "petg")], [1, 1, 4, 4])
        finally:
            for key in tuple(sys.modules):
                if key == package.__name__ or key.startswith(package.__name__ + "."):
                    sys.modules.pop(key, None)
