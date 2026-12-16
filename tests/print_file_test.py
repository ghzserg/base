"""Реальные файлы G-code и 3MF: сканирование, выбор платы и контроль целостности."""
import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_source
from printer_boot import PrinterClock


FILE_MUTATIONS = (
    Mutation("file_ignore_header", "искусственная / FAST KAMP", "header",
             "AD5X", False, "zmod.py",
             "if self._set_kamp_from_header(f.buffer):", "if False:", "file.header"),
    Mutation("file_ignore_md5", "искусственная / 3MF MD5", "corrupt",
             "C5-Pro", False, "zmod.py",
             "if expected_md5 and current_md5 != expected_md5:", "if False:", "file.corrupt"),
    Mutation("file_wrong_plate_colors", "искусственная / цвета платы", "archive",
             "AD5X", False, "zmod.py",
             "if idx == plate:", "if True:", "file.archive"),
)


class PrintFileTest(MatrixCase):
    def runTest(self):
        for check in ("header", "scan", "archive", "corrupt"):
            self.run_contract(check)

    def run_contract(self, check, mutation=None):
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        source = DEPS / self.profile.repo / ".shell/zmod.py"
        module_path = source.parent if self.new else directory / "extras"
        self.assertEqual((module_path / "zmod.py").read_bytes(), source.read_bytes())
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            if mutation:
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
            require(mod.get_plates(name), [1, 3])
            require(mod.get_plate(command(PLATE=2), name), 3)
            require(mod.get_plate(command(PLATE=4), name), 1)
            require(mod.get_colors(name, 3), [(0, "#FF0000", "PLA"), (1, "#0000FF", "PLA")])
            require(mod._extract_3mf_gcode(name, cmd), "3mf_print/nested/model_3.gcode")
            require(target.read_bytes(), payload)
            require(calls, [bounds(15, 16, 35, 36, "ZEXCLUDE_MF")])
            self.assertRaises(ValueError, mod._3mf_path, "../outside.3mf")
