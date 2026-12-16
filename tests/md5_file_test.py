"""Проверка настоящего Python CHECK_MD5 и обработки его результата в Klipper."""
import hashlib
import tempfile
from pathlib import Path
from types import SimpleNamespace

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_source


MD5_FILE_MUTATIONS = (
    Mutation("md5_default_delete", "base#43 / 2dd130d",
             "corrupt_default", "AD5M-switch", False, "zmod.py",
             "gcmd.get('DELETE', 'False')", "gcmd.get('DELETE', 'True')", "md5.file.corrupt_default"),
    Mutation("md5_cancel", "искусственная",
             "corrupt_keep", "AD5M-switch", False, "zmod.py",
             'self.gcode.run_script_from_command("CANCEL_PRINT")', "pass", "md5.file.corrupt_keep"),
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
    # Отказ, наличие файла, отсутствие контрольной суммы.
    CASES = {
        "valid": (False, True, False),
        "valid_crlf": (False, True, False),
        "missing_name": (True, False, False),
        "missing_file": (True, False, False),
        "missing_md5": (False, True, True),
        "corrupt_keep": (True, True, False),
        "corrupt_default": (True, True, False),
        "corrupt_delete": (True, False, False),
        "corrupt_delete_lower": (True, False, False),
        "3mf": (False, True, False),
        "arc_g2": (False, True, False),
        "arc_g3": (False, True, False),
        "arc_swap_off": (False, True, False),
        "arc_g3_swap_off": (False, True, False),
        "linear_and_other_gcodes": (False, True, False),
        "plane_commands": (False, True, False),
        "corrupt_end": (True, True, False),
        "valid_large": (False, True, False),
        "valid_nested": (False, True, False),
        "valid_no_final_newline": (False, True, False),
        "empty": (False, True, True),
        "malformed_md5": (True, True, False),
        "duplicate_md5": (True, True, False),
        "arc_indented": (False, True, False),
        "arc_inline_comment": (False, True, False),
        "arc_comment_only": (False, True, False),
        "arc_tab": (False, True, False),
        "arc_compact": (False, True, False),
        "arc_lowercase": (False, True, False),
        "corrupt_start": (True, True, False),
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
                if check in ("missing_name", "missing_file"):
                    with self.assertLogs(level="ERROR") as log:
                        module.cmd_CHECK_MD5(gcmd)
                else:
                    module.cmd_CHECK_MD5(gcmd)
            except CommandError:
                rejected = True
            if check in ("missing_name", "missing_file"):
                self.assertEqual(len(log.records), 1)
                self.assertTrue(log.records[0].getMessage().startswith("zmod MD5:"))
                self.assertIsInstance(log.records[0].exc_info[1], OSError)
            reject = expected[0]
            warning = check in ("arc_g2", "arc_g3", "arc_indented", "arc_tab",
                                "arc_compact", "arc_lowercase", "plane_commands")
            wanted = (reject, expected[1], int(reject),
                      int(not reject and check != "3mf"), warning,
                      expected[2])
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
        host = m.host
        self.assertEqual(m.render("_CHECK_START_PRINT", FILENAME="test.gcode"),
                         ['RUN_SHELL_COMMAND CMD=check_start_print PARAMS="test.gcode"'])
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            variables = work / "variables.cfg"
            variables.write_text("[Variables]\ncheck_md5 = 0\nother = 42\n")
            m.config.set("save_variables", "filename", str(variables))
            host.objects["aio_executor"] = SimpleNamespace(
                allocate_executor=lambda _: SimpleNamespace(
                    submit=lambda func, *args, **kwargs: func(*args, **kwargs)))
            save = load_module(directory, "extras/save_variables.py").load_config(
                host.section(m.config, "save_variables"))
            host.objects["save_variables"] = save
            namespace = {}
            source = (DEPS / "z_ff5m" / ".shell/zmod.py").read_text()
            exec(compile(source, "zmod.py", "exec"), namespace)
            module = namespace["zmod"].__new__(namespace["zmod"])
            module.gcode = host.dispatch
            module.lang = self.lang
            module.sdcard_dirname = str(work)
            module.reactor = SimpleNamespace(monotonic=lambda: 0.0, NOW=0,
                                             pause=lambda _: None)
            host.dispatch.register_command("CHECK_MD5", module.cmd_CHECK_MD5)
            for check, reject in (("valid", False), ("corrupt_delete", True),
                                  ("valid", False)):
                host.execute("SAVE_VARIABLE VARIABLE=check_md5 VALUE=0")
                name = self.make_file(work, check)
                command = f'CHECK_MD5 FILENAME="{name}" DELETE=True\nTEST_MD_MARK'
                boundaries = {"TEST_MD_MARK", "CANCEL_PRINT"}
                if reject:
                    reason = (f"MD5 файла {name} не совпадает. Файл удалён." if self.lang == "ru"
                              else f"File {name} MD5 mismatch. File deleted.")
                    with self.expect_command_error(m.error, reason):
                        host.execute(command, boundaries=boundaries)
                else:
                    host.execute(command, boundaries=boundaries)
                self.assertEqual(save.allVariables["check_md5"], int(not reject))
                self.assertEqual(save.allVariables["other"], 42)
                self.assertEqual(name.exists(), not reject)
                commands = [entry[1] for entry in host.trace]
                self.assertEqual(commands.count("CANCEL_PRINT"), int(reject))
                self.assertEqual("TEST_MD_MARK" in commands, not reject)
