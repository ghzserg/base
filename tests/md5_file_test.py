"""Проверка настоящего checkMD5.sh и обработки его результата в Klipper."""
import hashlib
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_source


MD5_FILE_MUTATIONS = (
    Mutation("md5_file_ignore_mismatch", "целостность файла",
             "corrupt_keep", "AD5M-switch", False, "zmod.py",
             "elif digest.hexdigest().encode('ascii') != expected:", "elif False:", "md5.file.corrupt_keep"),
    Mutation("md5_file_no_delete", "удаление повреждённого файла",
             "corrupt_delete", "AD5X", False, "zmod.py",
             "os.unlink(filename)", "pass", "md5.file.corrupt_delete"),
    Mutation("md5_file_force_delete", "DELETE по умолчанию",
             "corrupt_default", "C5-Pro", False, "zmod.py",
             "if delete:", "if True:", "md5.file.corrupt_default"),
    Mutation("md5_file_no_3mf_exception", "распакованный 3MF",
             "3mf", "C5-Pro", False, "zmod.py",
             "'3mf_print/' in filename", "'unused_3mf_print/' in filename", "md5.file.3mf"),
    Mutation("md5_file_no_arc_warning", "дуги",
             "arc_g2", "AD5M-switch", False, "zmod.py",
             "if name not in commands:", "if False:", "md5.file.arc_g2"),
)


class Md5FileTest(MatrixCase):
    # Код результата, код выхода, наличие файла после проверки.
    CASES = {
        "valid": (5, 0, True),
        "valid_crlf": (5, 0, True),
        "missing_name": (1, 1, False),
        "missing_file": (2, 2, False),
        "missing_md5": (3, 3, True),
        "corrupt_keep": (7, 0, True),
        "corrupt_default": (7, 0, True),
        "corrupt_delete": (6, 0, False),
        "corrupt_delete_lower": (6, 0, False),
        "3mf": (5, 0, True),
        "arc_g2": (4, 0, True),
        "arc_g3": (4, 0, True),
        "arc_swap_off": (5, 0, True),
        "arc_g3_swap_off": (5, 0, True),
        "linear_and_other_gcodes": (5, 0, True),
        "plane_commands": (5, 0, True),
        "corrupt_end": (7, 0, True),
        "valid_large": (5, 0, True),
        "valid_nested": (5, 0, True),
        "valid_no_final_newline": (5, 0, True),
        "empty": (3, 3, True),
        "malformed_md5": (7, 0, True),
        "duplicate_md5": (7, 0, True),
        "arc_indented": (4, 0, True),
        "arc_inline_comment": (4, 0, True),
        "arc_comment_only": (4, 0, True),
        "arc_tab": (5, 0, True),
        "arc_compact": (5, 0, True),
        "arc_lowercase": (5, 0, True),
        "corrupt_start": (7, 0, True),
    }

    def runTest(self):
        for check in self.CASES:
            self.run_contract(check)
        self.check_macros()

    def make_file(self, work, check):
        name = work / "модель с пробелом.gcode"
        if check == "valid_nested":
            name = work / "каталог" / "model\'s [1].gcode"
            name.parent.mkdir()
        if check == "3mf":
            name = work / "3mf_print" / name.name
            name.parent.mkdir()
        payload = "; печать\nSTART_PRINT\nG1 X12 Y34\nEND_PRINT\n".encode()
        if check == "empty":
            name.write_bytes(b"")
            return name
        # Фиксируем отличия старого grep от целевого парсера Klipper.
        if check == "arc_inline_comment":
            payload += b"G1 X0 ; G3 X10\n"
        elif check == "arc_comment_only":
            payload += b"; G2 X10\n"
        elif check == "arc_tab":
            payload += b"G2\tX10 Y10 I1 J2\n"
        elif check == "arc_compact":
            payload += b"G3X10Y10I1J2\n"
        elif check == "arc_lowercase":
            payload += b"g2 x10 y10 i1 j2\n"
        elif check == "arc_indented":
            payload += b"  G2 X10 Y10 I1 J2\n"
        elif check.startswith("arc_"):
            payload += (b"G3 X10 Y10 I1 J2\n" if check in ("arc_g3", "arc_g3_swap_off")
                        else b"G2 X10 Y10 I1 J2\n")
        if check == "linear_and_other_gcodes":
            payload += b"G0 X0\nG20\nG21\nG28\nG29\nG30\n"
        if check == "plane_commands":
            payload += b"G17\nG18\nG19\n"
        if check == "valid_large":
            payload += b"G1 X12 Y34\n" * 100000
        if check == "valid_crlf":
            payload = payload.replace(b"\n", b"\r\n")
        if check not in ("missing_name", "missing_file"):
            content = payload
            if check not in ("missing_md5", "3mf"):
                digest = hashlib.md5(payload).hexdigest().encode()
                if check == "corrupt_start":
                    content = payload.replace(b"START_PRINT", b"XTART_PRINT")
                elif check == "corrupt_end":
                    content = payload.replace(b"END_PRINT", b"END_PRINX")
                elif check.startswith("corrupt"):
                    content = payload.replace(b"X12", b"X13")
                content += b"; MD5: " + digest + (b"\r\n" if check == "valid_crlf" else b"\n")
                if check == "valid_no_final_newline":
                    content = content.rstrip(b"\n")
                elif check == "malformed_md5":
                    content = payload + b"; MD5: invalid\n"
                elif check == "duplicate_md5":
                    content += b"; MD5: " + digest + b"\n"
            name.write_bytes(content)
        return name

    def run_contract(self, check, mutation=None):
        expected = self.CASES[check]
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            name = self.make_file(work, check)
            before = name.read_bytes() if name.exists() else None
            source = (DEPS / "z_ff5m" / ".shell/zmod.py").read_text()
            if mutation:
                source = mutate_source(source, mutation)
            namespace = {}
            exec(compile(source, "zmod.py", "exec"), namespace)
            module = namespace["zmod"].__new__(namespace["zmod"])
            calls, messages = [], []
            class CommandError(Exception):
                pass
            supported = dict.fromkeys(("G2", "G3")) if check.endswith("swap_off") else {}
            module.gcode = SimpleNamespace(gcode_handlers=supported,
                                           run_script_from_command=calls.append)
            module.lang = "en"
            module.sdcard_dirname = str(work)
            module.reactor = SimpleNamespace(monotonic=lambda: 0.0, NOW=0,
                                             pause=lambda _: None)
            params = {"FILENAME": "" if check == "missing_name" else str(name)}
            if check in ("corrupt_delete", "corrupt_delete_lower"):
                params["DELETE"] = "True" if check == "corrupt_delete" else "true"
            gcmd = SimpleNamespace(get=params.get, respond_raw=messages.append,
                                   respond_info=messages.append, error=CommandError)
            rejected = False
            try:
                module.cmd_CHECK_MD5(gcmd)
            except CommandError:
                rejected = True
            reject = expected[0] in (1, 2, 6, 7)
            warning = check in ("arc_g2", "arc_g3", "arc_indented", "arc_tab",
                                "arc_compact", "arc_lowercase", "plane_commands")
            wanted = (reject, expected[2], int(reject),
                      int(not reject and check != "3mf"), warning,
                      expected[0] == 3)
            actual = (rejected, name.exists(), calls.count("CANCEL_PRINT"),
                      calls.count("SAVE_VARIABLE VARIABLE=check_md5 VALUE=1"),
                      any("Unsupported commands:" in msg for msg in messages),
                      any("has no MD5 checksum" in msg for msg in messages))
            if actual != wanted:
                raise ContractViolation("md5.file." + check, f"{actual} вместо {wanted}")
            if name.exists():
                self.assertEqual(name.read_bytes(), before)

    def check_macros(self):
        m = self.macros()
        self.assertEqual(m.render("_CHECK_START_PRINT", FILENAME="test.gcode"),
                         ['RUN_SHELL_COMMAND CMD=check_start_print PARAMS="test.gcode"'])
