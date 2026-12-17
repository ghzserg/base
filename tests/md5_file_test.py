"""Проверка настоящего Python CHECK_MD5 и обработки его результата в Klipper."""
import hashlib
import os
import tempfile
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from harness import DEPS, MatrixCase, load_module
from historical_test import ContractViolation, Mutation, mutate_source
from module_registry_test import selected_mod_source
from sd_source import load_virtual_sd, virtual_sd_source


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
    Mutation("md5_file_skip_3mf_repeat", "повторная печать G-code",
             "3mf", "C5-Pro", False, "zmod.py",
             "if 'unzip/' in filename:", "if 'unzip/' in filename or '3mf_print/' in filename:", "md5.file.3mf"),
    Mutation("md5_file_check_unzip", "родной экран",
             "unzip", "AD5M-switch", False, "zmod.py",
             "if 'unzip/' in filename:", "if False:", "md5.file.unzip"),
    Mutation("md5_file_no_arc_warning", "дуги",
             "arc_g2", "AD5M-switch", False, "zmod.py",
             "if name not in commands:", "if False:", "md5.file.arc_g2"),
    Mutation("md5_skip_explicit", "целостность / повторная проверка",
             "cached_other_file", "AD5M-switch", False, "zmod.py",
             "        digest = hashlib.md5()", "        return\n        digest = hashlib.md5()", "md5.file.cached_other_file"),
    Mutation("md5_skip_changed", "целостность / изменённый файл",
             "cached_changed_file", "AD5X", False, "zmod.py",
             "elif digest.hexdigest().encode('ascii') != expected:", "elif False:", "md5.file.cached_changed_file"),
    Mutation("md5_no_throttle", "паузы реактора",
             "valid_large", "AD5M-switch", False, "zmod.py",
             "if now - self._throttle_t >= WORK_SLICE:", "if False:", "md5.file.valid_large"),
    Mutation("md5_ignore_plane_fallback", "родной Klipper AD5M / выбор плоскости",
             "plane_fallback", "AD5M-switch", False, "zmod.py",
             "if self.printer.lookup_object('gcode_macro _G17', None) is not None:",
             "if False:", "md5.file.plane_fallback"),
    Mutation("md5_no_started_message", "консоль / начало проверки",
             "valid", "AD5M-switch", False, "zmod.py",
             'gcmd.respond_raw("info " + message.replace("{filename}", filename))\n                # Обрабатываем',
             "pass\n                # Обрабатываем", "md5.file.valid"),
    Mutation("md5_verified_hidden", "консоль / префикс успешной проверки",
             "valid", "AD5X", False, "zmod.py",
             'gcmd.respond_raw("info " + message.replace("{filename}", filename))\n            if unsupported:',
             'gcmd.respond_info(message.replace("{filename}", filename))\n            if unsupported:', "md5.file.valid"),
    Mutation("md5_repeat_silent", "консоль / повторная проверка",
             "cached_same_file", "C5-Pro", False, "zmod.py",
             'gcmd.respond_raw("info " + message.replace("{filename}", filename))\n                # Обрабатываем',
             "pass\n                # Обрабатываем", "md5.file.cached_same_file"),
    Mutation("md5_per_line_hash", "производительность / хеширование по строкам",
             "valid_large", "AD5M-switch", False, "zmod.py",
             "digest.update(block[hashed:])",
             "for line in block[hashed:].splitlines(keepends=True): digest.update(line)",
             "md5.file.valid_large"),
    Mutation("md5_per_line_throttle", "производительность / реактор на каждой строке",
             "valid_large", "AD5X", False, "zmod.py",
             "self._throttle()\n                    # Длинная строка",
             "for line in block.splitlines(): self._throttle()\n                    # Длинная строка",
             "md5.file.valid_large"),
    Mutation("md5_split_command", "граница блока / команда G-code",
             "block_boundary_arc", "C5-Pro", False, "zmod.py",
             "block += source.readline(UNPACK_CHUNK - (len(block) - start))",
             "pass", "md5.file.block_boundary_arc"),
    Mutation("md5_fd_leak", "ошибочный путь / утечка дескриптора",
             "directory", "AD5M-switch", False, "zmod.py",
             "with open(filename, 'rb', opener=lambda path, flags:\n                      os.open(path, flags | os.O_NONBLOCK)) as source:",
             "with os.fdopen(os.open(filename, os.O_RDONLY | os.O_NONBLOCK), 'rb') as source:",
             "md5.file.directory"),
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
        "3mf_corrupt": (True, True, False),
        "3mf_old": (False, True, True),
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
        "unzip": (False, True, False),
        "valid_long_line": (False, True, False),
        "block_boundary_md5": (False, True, False),
        "block_boundary_arc": (False, True, False),
        "long_line_continuation": (False, True, False),
        "long_line_split_md5": (True, True, False),
        "numbered_arcs": (False, True, False),
        "relative_path": (False, True, False),
        "cached_other_file": (True, True, False),
        "cached_changed_file": (True, True, False),
        "cached_same_file": (False, True, False),
        "cached_missing_md5": (False, True, True),
        "fifo": (True, True, False),
        "directory": (True, True, False),
        "long_md5": (True, True, False),
        "plane_fallback": (False, True, False),
        "replaced_during_scan": (True, True, False),
    }

    def runTest(self):
        for check in self.CASES:
            self.run_contract(check)
        self.check_macros()
        if self.profile.name == "AD5M-switch" and self.screen and not self.new and self.lang == "en":
            self.check_macros(legacy=True)

    def make_file(self, work, check):
        name = work / "модель с пробелом.gcode"
        if check == "valid_nested":
            name = work / "каталог" / "model\'s [1].gcode"
            name.parent.mkdir()
        if check.startswith("3mf") or check == "unzip":
            name = work / ("unzip" if check == "unzip" else "3mf_print") / name.name
            name.parent.mkdir()
        if check == "fifo":
            os.mkfifo(name)
            return name
        if check == "directory":
            name.mkdir()
            return name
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
        if check in ("plane_commands", "plane_fallback"):
            payload += b"G17\nG18\nG19\n"
        if check == "valid_large":
            payload += b"G1 X12 Y34\n" * 100000
        if check == "valid_long_line":
            payload += b";" + b"x" * (2 * 1024 * 1024) + b"\n"
        # UNPACK_CHUNK = 16 КБ: разделенная команда или MD5 после
        # короткого конца блока, и длинная строка с ложной командой.
        if check == "block_boundary_md5":
            payload = b";" + b"x" * (16382 - 2) + b"\n"
        elif check == "block_boundary_arc":
            payload = b";" + b"x" * (16383 - 2) + b"\nG2X10Y10I1J2\n"
        elif check == "long_line_continuation":
            payload = b";" + b"x" * 16383 + b"G2 X10\nG1 X12\n"
        elif check == "long_line_split_md5":
            payload = b";" + b"x" * (16382 - 1) + b"; MD5: invalid\n"
        elif check == "numbered_arcs":
            payload += b"N42 g2X10Y10I1J2\n  N 43 G18\nN44 G20\n"
        if check == "valid_crlf":
            payload = payload.replace(b"\n", b"\r\n")
        if check not in ("missing_name", "missing_file"):
            content = payload
            if check in ("3mf", "3mf_corrupt"):
                # Заголовок агента: MD5 всего тела после первой строки.
                digest = hashlib.md5(payload).hexdigest().encode()
                content = b"; MD5:" + digest + b"\n" + (payload.replace(b"X12", b"X13") if check == "3mf_corrupt" else payload)
            elif check not in ("missing_md5", "3mf_old", "unzip"):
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
                elif check == "long_md5":
                    content = payload + b"; MD5: " + b"0" * 65536 + b"\n"
            name.write_bytes(content)
        return name

    def run_contract(self, check, mutation=None):
        expected = self.CASES[check]
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            cached = check.startswith("cached_")
            reuse = check in ("cached_same_file", "cached_missing_md5")
            filename_case = ("missing_md5" if check == "cached_missing_md5" else "valid" if reuse
                             else "corrupt_keep" if cached else "corrupt_delete"
                             if check == "replaced_during_scan" else check)
            name = self.make_file(work, filename_case)
            before = name.read_bytes() if name.is_file() else None
            source = (DEPS / self.profile.repo / ".shell/zmod.py").read_text()
            if mutation:
                source = mutate_source(source, mutation)
            namespace = {}
            exec(compile(source, "zmod.py", "exec"), namespace)
            updates = []
            class CountingDigest:
                def __init__(self):
                    self.digest = hashlib.md5()

                def update(self, data):
                    updates.append(len(data))
                    self.digest.update(data)

                def hexdigest(self):
                    return self.digest.hexdigest()

            namespace["hashlib"] = SimpleNamespace(md5=CountingDigest)
            module = namespace["zmod"].__new__(namespace["zmod"])
            calls, messages = [], []
            class CommandError(Exception):
                pass
            supported = dict.fromkeys(("G2", "G3")) if check.endswith("swap_off") else {}
            if check == "plane_fallback":
                supported.update(dict.fromkeys(("G17", "G18", "G19")))
            module.printer = SimpleNamespace(lookup_object=lambda name, default=None:
                True if check == "plane_fallback" and name == "gcode_macro _G17" else default)
            module.gcode = SimpleNamespace(gcode_handlers=supported,
                                           run_script_from_command=calls.append)
            module.lang = "en"
            module.md5_messages = dict.fromkeys(("started", "cached", "missing", "verified", "mismatch", "deleted", "failed", "unsupported"), "")
            module.sdcard_dirname = str(work)
            # Время действительно проходит, в том числе внутри длинной строки.
            clock = count(step=namespace["WORK_SLICE"])
            pauses = []
            replacement = work / "replacement"
            if check == "replaced_during_scan":
                replacement.write_bytes(b"new upload")

            def pause(_):
                pauses.append(1)
                if replacement.exists():
                    os.replace(replacement, name)

            module.reactor = SimpleNamespace(monotonic=lambda: next(clock), NOW=0, pause=pause)
            params = {"FILENAME": "" if check == "missing_name" else str(name)}
            if check == "relative_path":
                params["FILENAME"] = name.name
            if check == "corrupt_keep":
                params["DELETE"] = "False"
            if check in ("corrupt_delete", "corrupt_delete_lower", "replaced_during_scan"):
                params["DELETE"] = "true" if check == "corrupt_delete_lower" else "True"
            gcmd = SimpleNamespace(get=params.get, respond_raw=messages.append,
                                   respond_info=messages.append, error=CommandError)
            if cached:
                if reuse:
                    valid = name
                elif check == "cached_changed_file":
                    # Предварительно проверяем этот же путь с правильным MD5.
                    valid = self.make_file(work, "valid")
                else:
                    other = work / "other"
                    other.mkdir()
                    valid = self.make_file(other, "valid")
                params["FILENAME"] = str(valid)
                module.cmd_CHECK_MD5(gcmd)
                if check == "cached_changed_file":
                    info = name.stat()
                    name.write_bytes(before)
                    os.utime(name, ns=(info.st_atime_ns, info.st_mtime_ns))
                params.clear()
                module.virtual_sdcard = SimpleNamespace(file_path=lambda: str(name))
                calls.clear()
                messages.clear()
                pauses.clear()
                updates.clear()
            rejected = False
            logged = check in ("missing_name", "missing_file", "fifo", "directory", "long_md5", "long_line_split_md5",
                               "replaced_during_scan")
            descriptors = len(os.listdir("/proc/self/fd"))
            try:
                if logged:
                    with self.assertLogs(level="WARNING") as log:
                        module.cmd_CHECK_MD5(gcmd)
                else:
                    module.cmd_CHECK_MD5(gcmd)
            except CommandError:
                rejected = True
            if logged:
                self.assertEqual(len(log.records), 1)
                self.assertTrue(log.records[0].getMessage().startswith("zmod MD5:"))
                self.assertIsInstance(log.records[0].exc_info[1],
                                      ValueError if check in ("long_md5", "long_line_split_md5") else OSError)
            reject = expected[0]
            warning = check in ("arc_g2", "arc_g3", "arc_indented", "arc_tab",
                                "arc_compact", "arc_lowercase", "plane_commands", "plane_fallback",
                                "block_boundary_arc", "numbered_arcs")
            wanted_calls = (["SAVE_VARIABLE VARIABLE=check_md5 VALUE=0", "CANCEL_PRINT"]
                            if reject else [] if check == "unzip"
                            else ["SAVE_VARIABLE VARIABLE=check_md5 VALUE=1"])
            if check != "unzip":
                wanted_calls.insert(0, "SAVE_VARIABLE VARIABLE=check_md5 VALUE=0")
            wanted = (reject, expected[1], wanted_calls, warning, expected[2])
            actual = (rejected, name.exists(), calls,
                      any("Unsupported commands:" in msg for msg in messages),
                      any("has no MD5 checksum" in msg for msg in messages))
            if actual != wanted:
                raise ContractViolation("md5.file." + check, f"{actual} вместо {wanted}")
            # Проверяем именно видимые в консоли сообщения, их порядок и
            # отсутствие ложного «MD5 совпала» после предупреждения/ошибки.
            if check in ("missing_name", "missing_file", "fifo", "directory", "unzip"):
                info = []
            else:
                info = [f"info Started MD5 check {name}"]
                if not reject and not expected[2]:
                    info.append(f"info File {name} verified successfully. MD5 checksum matches.")
            actual_info = [msg for msg in messages if not msg.startswith("!! ")]
            if actual_info != info:
                raise ContractViolation("md5.file." + check, f"{actual_info} вместо {info}")
            if reuse and not updates:
                raise ContractViolation("md5.file." + check, "Повторная проверка не прочитала файл")
            if name.is_file():
                self.assertEqual(name.read_bytes(), b"new upload" if check == "replaced_during_scan" else before)
            if len(os.listdir("/proc/self/fd")) != descriptors:
                raise ContractViolation("md5.file." + check, "Утечка файлового дескриптора")
            if check in ("valid_large", "valid_long_line"):
                if not pauses:
                    raise ContractViolation("md5.file." + check, "Реактору не отдано управление")
                # Не меряем нестабильное время runner: количество операций
                # должно зависеть от блоков, а не от числа строк G-code.
                limit = len(before) // namespace["UNPACK_CHUNK"] + 4
                if len(updates) > limit or len(pauses) > limit:
                    raise ContractViolation("md5.file." + check,
                                            f"Построчная обработка: {len(updates)} hash, {len(pauses)} yields, лимит {limit}")
            if check in ("block_boundary_arc", "numbered_arcs"):
                names = "G2" if check == "block_boundary_arc" else "G18, G2"
                if f"!! Unsupported commands: {names}. Check arc approximation and Z-Hop settings in Orca." not in messages:
                    raise ContractViolation("md5.file." + check, f"Неверные команды на границе блока: {messages}")

    def check_macros(self, legacy=False):
        m = self.macros()
        host = m.host
        self.assertEqual(m.render("_CHECK_START_PRINT", FILENAME="test.gcode"),
                         ['RUN_SHELL_COMMAND CMD=check_start_print PARAMS="test.gcode"'])
        tree, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            variables = work / "variables.cfg"
            variables.write_text("[Variables]\ncheck_md5 = 0\nother = 42\n")
            m.config.set("save_variables", "filename", str(variables))
            host.objects["aio_executor"] = SimpleNamespace(
                allocate_executor=lambda _: SimpleNamespace(
                    submit=lambda func, *args, **kwargs: func(*args, **kwargs),
                    wrap_obj=lambda obj: obj))
            save = load_module(directory, "extras/save_variables.py").load_config(
                host.section(m.config, "save_variables"))
            host.objects["save_variables"] = save

            # Берём именно установленный модуль выбранного профиля.
            selected = selected_mod_source(tree, directory, self.new, "zmod")
            self.assertFalse(m.config.has_section("gcode_macro CHECK_MD5"))
            if legacy:
                section = "gcode_macro CHECK_MD5"
                m.config.add_section(section)
                m.config.set(section, "gcode", "LEGACY_MD5")
                host.objects[section] = host.macro.GCodeMacro(host.section(m.config, section))
                old_handler = host.dispatch.ready_gcode_handlers["CHECK_MD5"]
            module = load_module(selected.parent, selected.name).load_config(
                host.section(m.config, "zmod"))
            host.objects["zmod"] = module
            sd_source = virtual_sd_source(tree, directory, self.new)
            sd_class = load_virtual_sd(sd_source, tree, self.context.work).VirtualSD
            sd = sd_class.__new__(sd_class)
            sd.current_file = sd.work_timer = None
            sd.sdcard_dirname = str(work)
            host.objects["virtual_sdcard"] = sd
            host.reactor.NOW = 0.
            host.reactor.pause = lambda _: None
            host.send_event("klippy:ready")
            self.assertIn("CHECK_MD5", host.dispatch.ready_gcode_handlers)
            if legacy:
                self.assertIsNot(host.dispatch.ready_gcode_handlers["CHECK_MD5"], old_handler)

            # Реальные обработчики дуг и плоскостей из выбранного Klipper.
            if m.config.has_section("gcode_arcs"):
                host.objects["gcode_move"] = SimpleNamespace()
                host.objects["gcode_arcs"] = load_module(directory, "extras/gcode_arcs.py").load_config(
                    host.section(m.config, "gcode_arcs"))
                self.assertIn("G2", host.dispatch.ready_gcode_handlers)
                self.assertIn("G3", host.dispatch.ready_gcode_handlers)
            responses = []
            host.dispatch.register_output_handler(responses.append)
            for check, commands in (("arc_g2", {"G2"}), ("plane_commands", {"G17", "G18", "G19"})):
                name = self.make_file(work, check)
                responses.clear()
                host.execute(f'CHECK_MD5 FILENAME="{name}"')
                unsupported = commands - host.dispatch.ready_gcode_handlers.keys()
                if m.config.has_section("gcode_macro _G17"):
                    unsupported.update(commands & {"G17", "G18", "G19"})
                template = m.config.get("zmod", "md5_unsupported")
                prefix = template.split("{commands}")[0]
                warning = [msg for msg in responses if prefix in msg]
                self.assertEqual(len(warning), int(bool(unsupported)))
                if unsupported:
                    self.assertEqual(warning, ["!! " + template.replace("{commands}", ", ".join(sorted(unsupported)))])

            boundaries = {"TEST_MD_MARK", "CANCEL_PRINT"}

            def execute(name, reject=False, delete=True, explicit=False):
                responses.clear()
                command = f'CHECK_MD5 DELETE={delete}'
                if explicit:
                    command += f' FILENAME="{name}"'
                command += "\nTEST_MD_MARK"
                with name.open("rb") as current:
                    sd.current_file = current
                    try:
                        if reject:
                            template = m.config.get("zmod", "md5_deleted" if delete else "md5_mismatch")
                            reason = template.replace("{filename}", str(name))
                            if self.lang == "ru":
                                expected = f"В файле {name} не совпала MD5 сумма. "
                                expected += "Файл удален. " if delete else ""
                                self.assertEqual(reason, expected + "Печать отменена")
                            elif self.lang == "en":
                                expected = f"File {name} MD5 mismatch. "
                                expected += "File deleted. " if delete else ""
                                self.assertEqual(reason, expected + "Print canceled")
                            with self.expect_command_error(m.error, reason):
                                host.execute(command, boundaries=boundaries)
                        else:
                            host.execute(command, boundaries=boundaries)
                    finally:
                        sd.current_file = None
                started = "info " + m.config.get("zmod", "md5_started").replace("{filename}", str(name))
                verified = "info " + m.config.get("zmod", "md5_verified").replace("{filename}", str(name))
                cached_msg = "info " + m.config.get("zmod", "md5_cached").replace("{filename}", str(name))
                expected_info = [started] if reject else [started, verified]
                self.assertEqual([msg for msg in responses if msg in (started, verified, cached_msg)],
                                 expected_info, responses)
                self.assertEqual(save.allVariables["check_md5"], int(not reject))
                self.assertEqual(save.allVariables["other"], 42)
                self.assertEqual(name.exists(), not (reject and delete))
                commands = [entry[1] for entry in host.trace]
                self.assertEqual(commands.count("CANCEL_PRINT"), int(reject))
                self.assertEqual("TEST_MD_MARK" in commands, not reject)

            # Каждый явный вызов проверяет файл заново.
            first = self.make_file(work, "valid")
            with patch.object(module, "_throttle", wraps=module._throttle) as throttle:
                execute(first, explicit=True)
                self.assertGreater(throttle.call_count, 0)
                throttle.reset_mock()
                execute(first, explicit=True)
                self.assertGreater(throttle.call_count, 0)
                execute(first)
                self.assertGreater(throttle.call_count, 0)

            # Успешная проверка A не позволяет запустить повреждённый B.
            execute(first, explicit=True)
            other = work / "other"
            other.mkdir()
            second = self.make_file(other, "corrupt_delete")
            execute(second, reject=True)

            # Тот же путь после записи новых данных тоже нужно проверять.
            execute(first, explicit=True)
            info = first.stat()
            first.write_bytes(first.read_bytes().replace(b"X12", b"X13"))
            os.utime(first, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000000))
            execute(first, reject=True, delete=False)
            first = self.make_file(work, "valid")

            # Ошибка отложенной подготовки не оставляет право пропустить проверку.
            execute(first, explicit=True)
            host.get_state_message = lambda: ("ready", "ready")
            host.objects["print_stats"] = SimpleNamespace(state="standby")
            called = []
            def fail(gcmd):
                called.append(True)
                raise gcmd.error("MD5 preparation failed")
            host.dispatch.register_command("TEST_MD_PREPARE_FAIL", fail)
            pending = ("TEST_MD_PREPARE_FAIL",)
            module._print_pending = pending
            with self.assertLogs(level="WARNING") as log:
                module._run_prepared_print(0., pending)
            self.assertEqual(called, [True])
            self.assertTrue(all(record.getMessage() == "MD5 preparation failed" for record in log.records), log.output)
            self.assertIsNone(module._print_pending)
            with patch.object(module, "_throttle", wraps=module._throttle) as throttle:
                execute(first)
                self.assertGreater(throttle.call_count, 0)
            execute(first, explicit=True)
            host.execute("_ZMOD_CANCEL_PREPARED")
