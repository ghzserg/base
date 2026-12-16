"""Проверка настоящего checkMD5.sh и обработки его результата в Klipper."""
import hashlib
import shlex
import tempfile
from pathlib import Path
from types import SimpleNamespace

from harness import DEPS, MatrixCase, isolated_sh, load_module
from historical_test import ContractViolation, Mutation, mutate_source


MD5_FILE_MUTATIONS = (
    Mutation("md5_file_ignore_mismatch", "искусственная / целостность файла",
             "corrupt_keep", "AD5M-switch", False, "checkMD5.sh",
             'if [ "_${LOCAL_MD5}" = "_${ORIG_MD5}" ]; then',
             'if true; then', "md5.file.corrupt_keep"),
    Mutation("md5_file_no_delete", "искусственная / удаление повреждённого файла",
             "corrupt_delete", "AD5X", False, "checkMD5.sh",
             '/bin/rm -f "${FILE_NAME}"', ':', "md5.file.corrupt_delete"),
    Mutation("md5_file_force_delete", "искусственная / DELETE по умолчанию",
             "corrupt_default", "C5-Pro", False, "checkMD5.sh",
             'if [ "true" = "${DELETE_FILE}" ] || [ "True" = "${DELETE_FILE}" ]; then',
             'if true; then', "md5.file.corrupt_default"),
    Mutation("md5_file_no_3mf_exception", "искусственная / распакованный 3MF",
             "3mf", "C5-Pro", False, "checkMD5.sh",
             '*"3mf_print/"*)', '*"unused_3mf_print/"*)', "md5.file.3mf"),
    Mutation("md5_file_no_arc_warning", "искусственная / дуги",
             "arc_g2", "AD5M-switch", False, "checkMD5.sh",
             'if grep -q -e \'G2 \' -e \'G3 \' "${FILE_NAME}"; then',
             'if false; then', "md5.file.arc_g2"),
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

    def prepare_script(self, work, mutation=None):
        source = (DEPS / self.profile.repo / ".shell/checkMD5.sh").read_text()
        if mutation:
            source = mutate_source(source, mutation)
        # Только путь к изолированному файлу переменных; алгоритм не заменяем.
        source = source.replace("/opt/config/mod_data/variables.cfg", str(work / "variables.cfg"))
        script = work / "checkMD5.sh"
        script.write_text(source)
        return script

    def execute_script(self, work, script, args):
        # Утилиты awk, grep, md5sum, sed, rm настоящие; задержка после записи не нужна.
        code = ("set +u\nsleep() { :; }\nset -- " + shlex.join(args)
                + "\n( . " + shlex.quote(str(script)) + " )\nprintf '%s\\n' \"$?\"")
        return int(isolated_sh(work, code))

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
            script = self.prepare_script(work, mutation)
            variables = work / "variables.cfg"
            swap = int(check not in ("arc_swap_off", "arc_g3_swap_off"))
            variables.write_text(f"[Variables]\ncheck_md5 = 0\nswap = {swap}\nother = 42\n")
            name = self.make_file(work, check)
            before = name.read_bytes() if name.exists() else None
            args = ["" if check == "missing_name" else str(name)]
            if check == "corrupt_delete":
                args.append("True")
            elif check == "corrupt_delete_lower":
                args.append("true")
            elif check != "corrupt_default":
                args.append("False")
            exit_code = self.execute_script(work, script, args)
            actual = variables.read_text()
            status = next((line for line in actual.splitlines()
                           if line.startswith("check_md5 = ")), "")
            result = (status, exit_code, name.exists())
            wanted = (f"check_md5 = {expected[0]}", *expected[1:])
            if result != wanted:
                raise ContractViolation("md5.file." + check, f"{result} вместо {wanted}")
            self.assertIn("other = 42\n", actual)
            self.assertIn(f"swap = {swap}\n", actual)
            if name.exists():
                self.assertEqual(name.read_bytes(), before)

    def check_macros(self):
        # Настоящие CHECK_MD5, SAVE_VARIABLE и ZLOAD_VARIABLE. Внешний
        # процесс исполняется синхронно; отмена и G4 — границы стенда.
        m = self.macros()
        host = m.host
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            script = self.prepare_script(work)
            variables = work / "variables.cfg"
            variables.write_text("[Variables]\ncheck_md5 = 7\nswap = 0\nother = 42\n")
            m.config.set("save_variables", "filename", str(variables))
            host.objects["aio_executor"] = SimpleNamespace(
                allocate_executor=lambda _: SimpleNamespace(
                    submit=lambda func, *args, **kwargs: func(*args, **kwargs)))
            save = load_module(directory, "extras/save_variables.py").load_config(
                host.section(m.config, "save_variables"))
            host.objects["save_variables"] = save
            calls = []

            def shell(gcmd):
                args = shlex.split(gcmd.get("PARAMS"))
                calls.append((gcmd.get("CMD"), args, self.execute_script(work, script, args)))

            host.dispatch.register_command("RUN_SHELL_COMMAND", shell)
            reason = ("Проверка MD5 завершилась с ошибкой. Печать отменена." if self.lang == "ru"
                      else "MD5 check failed. Print canceled.")
            for check, expected, delete in (("valid", 5, "False"),
                                            ("corrupt_delete", 6, "True"),
                                            ("valid", 5, "False")):
                name = self.make_file(work, check)
                calls.clear()
                command = f'CHECK_MD5 FILENAME="{name}" DELETE={delete}\nTEST_MD_MARK'
                boundaries = {"RESPOND", "G4", "TEST_MD_MARK", "CANCEL_PRINT"}
                if expected == 6:
                    with self.expect_command_error(m.error, reason, "_FINAL_STOP_MD5"):
                        host.execute(command, boundaries=boundaries)
                else:
                    host.execute(command, boundaries=boundaries)
                self.assertEqual(calls, [("check_md5", [str(name), delete], 0)])
                self.assertEqual(save.allVariables["check_md5"], expected)
                self.assertEqual(save.allVariables["other"], 42)
                self.assertEqual(name.exists(), expected != 6)
                commands = [entry[1] for entry in host.trace]
                self.assertEqual(commands.count("CANCEL_PRINT"), int(expected == 6))
                self.assertEqual("TEST_MD_MARK" in commands, expected != 6)
                self.assertNotIn("G4", commands)
