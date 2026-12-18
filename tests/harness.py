"""Общий стенд регрессионных тестов Z-Mod."""
import configparser
import hashlib
import importlib.util
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


BASE = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("ZMOD_TEST_DEPS", BASE / ".test-deps")).resolve()
LANGS = tuple(os.environ.get("ZMOD_TEST_LANGS", "en").split(","))
GENERATOR_PYTHON = os.environ.get("ZMOD_GENERATOR_PYTHON", "python3.12")
FAMILIES = {"z_ff5m": "ff5m", "z_ad5x": "ad5x", "z_c5pro": "c5pro"}
STOCK = {
    "z_ff5m": "stock/opt/klipper/klippy",
    "z_ad5x": "stock5x/usr/prog/klipper/klippy",
    "z_c5pro": "stockc5pro/usr/prog/klipper/klippy",
}
KLIPPER_REPOS = ("FF", "zmod_klipper", "zmod_klipper_c5")
FIRMWARE_CONFIG = DEPS / "zmod/Native_firmware/config"


def klipper_dir(profile, new):
    if not new:
        return DEPS / "FF" / STOCK[profile.repo]
    repo = "zmod_klipper_c5" if profile.repo == "z_c5pro" else "zmod_klipper"
    return DEPS / repo / "klippy"


@lru_cache(maxsize=None)
def load_module(directory, filename):
    # Раздельные модули для всех пяти реализаций Klipper.
    path = directory / filename
    name = str(path)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KlipperHost:
    """Объекты принтера, необходимые для запуска реального кода Klipper."""

    def __init__(self, directory):
        self.configfile = load_module(directory, "configfile.py")
        self.gcode = load_module(directory, "gcode.py")
        self.macro = load_module(directory, "extras/gcode_macro.py")
        self.status = {}
        self.objects = {}
        self.handlers = defaultdict(list)
        self.rendered = set()
        self.chained = set()
        self.trace = []
        self.command_error = self.gcode.CommandError
        self.config_error = configparser.Error
        self.reactor = SimpleNamespace(monotonic=lambda: 0.,
                                       mutex=nullcontext,
                                       assert_no_pause=nullcontext)
        self.dispatch = self.gcode.GCodeDispatch(self)
        self.objects["gcode"] = self.dispatch
        self.dispatch.register_output_handler(self.check_response)

    def check_response(self, response):
        if response.startswith("// Unknown command:"):
            raise self.command_error(response)

    def get_start_args(self):
        return {}

    def add_object(self, name, obj):
        self.objects[name] = obj

    def lookup_object(self, name, default=None):
        if name in self.objects:
            return self.objects[name]
        if name in self.status:
            return SimpleNamespace(get_status=lambda eventtime: self.status[name])
        return default

    def lookup_objects(self, module=None):
        return [(name, self.lookup_object(name))
                for name in set(self.objects) | set(self.status)
                if module is None or name.split()[0] == module]

    def get_reactor(self):
        return self.reactor

    def register_event_handler(self, event, callback):
        self.handlers[event].append(callback)

    def send_event(self, event, *args):
        return [callback(*args) for callback in self.handlers[event]]

    def load_object(self, config, name):
        return self.objects[name]

    def invoke_shutdown(self, message):
        # Внутренняя авария не является ожидаемой ошибкой команды.
        raise AssertionError(f"Неожиданный shutdown Klipper: {message}")

    def read_config(self, path, included=None):
        # В Klipper 14 read_config не обрабатывает include; используем его
        # штатный ConfigFileReader. У родных версий — PrinterConfig.
        modern = hasattr(self.configfile, "ConfigFileReader")
        if modern:
            reader = self.configfile.ConfigFileReader()
            read_file = "read_config_file"
        else:
            reader = self.configfile.PrinterConfig(self)
            read_file = "_read_config_file"
        read = getattr(reader, read_file)

        def track(filename):
            if included is not None:
                included.append(Path(filename).resolve())
            return read(filename)

        with patch.object(reader, read_file, track):
            if modern:
                return reader.build_fileconfig_with_includes(track(str(path)), str(path))
            return reader.read_config(str(path)).fileconfig

    def section(self, config, section):
        return self.configfile.ConfigWrapper(self, config, {}, section)

    def load_macros(self, config, compiled_templates=None):
        engine = self.macro.PrinterGCodeMacro(self.section(config, "printer"))
        if compiled_templates is not None:
            compile_source = engine.env.compile

            def compile_once(source):
                # Разделяем только скомпилированный код. Каждый запуск получает
                # собственные шаблоны, контексты и переменные Klipper.
                if source not in compiled_templates:
                    compiled_templates[source] = compile_source(source)
                return compiled_templates[source]

            engine.env.compile = compile_once
        self.objects["gcode_macro"] = engine
        for section in config.sections():
            wrapper = self.section(config, section)
            if section.startswith("gcode_macro "):
                macro = self.macro.GCodeMacro(wrapper)
                self.objects[section] = macro
                self.status[section] = macro.variables
            else:
                for key in config.options(section):
                    if key == "gcode" or key.endswith("_gcode"):
                        engine.load_template(wrapper, key)

    def set_variable(self, name, variable, value):
        section = "gcode_macro " + name
        macro = self.objects[section]
        params = {"MACRO": name, "VARIABLE": variable, "VALUE": value}
        line = f"SET_GCODE_VARIABLE MACRO={name} VARIABLE={variable} VALUE={value}"
        command = self.gcode.GCodeCommand(
            self.dispatch, "SET_GCODE_VARIABLE", line, params, False)
        macro.cmd_SET_GCODE_VARIABLE(command)
        self.status[section] = macro.variables

    def render(self, name, params):
        # Klipper определяет имя команды через split(), включая секции с двойным пробелом.
        section = next(section for section in self.objects
                       if section.startswith("gcode_macro ")
                       and section.split()[1].upper() == name.upper())
        macro = self.objects[section]
        params = {key: str(value) for key, value in params.items()}
        line = " ".join([name] + [f"{key}={value}" for key, value in params.items()])
        command = self.gcode.GCodeCommand(self.dispatch, name, line, params, False)
        with patch.object(self.dispatch, "run_script_from_command") as execution:
            macro.cmd(command)
            execution.assert_called_once()
            self.rendered.add(name.upper())
            return execution.call_args.args[0]

    def execute(self, script, external=(), boundaries=()):
        # Сценарий карты перехватывает только команды на границе оборудования.
        dispatch = self.dispatch
        self.trace = []
        handlers = dispatch.ready_gcode_handlers.copy()

        def trace(kind, handler=None):
            def callback(gcmd):
                name = gcmd.get_command()
                self.trace.append((kind, name, gcmd.get_commandline()))
                if handler is not None:
                    handler(gcmd)
                if kind == "macro":
                    self.chained.add(name)
            return callback

        for section in self.objects:
            if section.startswith("gcode_macro "):
                name = section.split()[1].upper()
                if name in handlers:
                    handlers[name] = trace("macro", handlers[name])
        handlers["SET_GCODE_VARIABLE"] = trace("variable", handlers["SET_GCODE_VARIABLE"])
        handlers.update((name, trace("external")) for name in external)
        handlers.update((name, trace("boundary")) for name in boundaries)
        dispatch._handle_ready()
        try:
            with patch.object(dispatch, "gcode_handlers", handlers):
                dispatch.run_script(script)
        finally:
            for section, macro in self.objects.items():
                if section.startswith("gcode_macro ") and hasattr(macro, "variables"):
                    self.status[section] = macro.variables
        return self.trace


@dataclass(frozen=True)
class Profile:
    name: str
    repo: str
    machine: str
    motion: int = 0


PROFILES = (
    Profile("AD5M-switch", "z_ff5m", "Adventurer5M"),
    Profile("AD5M-motion", "z_ff5m", "Adventurer5M", 1),
    Profile("AD5M-Pro-switch", "z_ff5m", "Adventurer5MPro"),
    Profile("AD5M-Pro-motion", "z_ff5m", "Adventurer5MPro", 1),
    Profile("AD5X", "z_ad5x", "AD5X"),
    Profile("C5", "z_c5pro", "Creator5"),
    Profile("C5-Pro", "z_c5pro", "Creator5Pro"),
)


def run(args, **kwargs):
    result = subprocess.run(args, text=True, capture_output=True, **kwargs)
    if result.returncode:
        raise AssertionError(f"{args[0]} ({result.returncode}):\n"
                             f"{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def fragment(source, start, end):
    begin = source.index(start)
    return source[begin:source.index(end, begin + len(start))]


def prepare_sources(work):
    # Генерация выполняется только в отдельной временной копии base.
    source = work / "base"
    source.mkdir()
    for path in BASE.glob("*.cfg"):
        shutil.copy2(path, source / path.name)
    shutil.copytree(BASE / "csv", source / "csv")
    run(["bash", "-ec", 'python3() { "$ZMOD_GENERATOR_PYTHON" "$@"; }; source Make.sh'],
        cwd=source / "csv", env=dict(os.environ, ZMOD_GENERATOR_PYTHON=GENERATOR_PYTHON))
    return work / "translate"


def isolated_sh(root, code):
    # Внутри доступны только тестовое дерево, системные утилиты и их библиотеки.
    args = ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc",
            "--unshare-uts", "--die-with-parent", "--cap-drop", "ALL",
            "--bind", str(root), str(root), "--dev", "/dev",
            "--ro-bind", "/usr/bin", "/bin", "--ro-bind", "/lib", "/lib",
            "--ro-bind", "/lib64", "/lib64", "--symlink", "/bin", "/usr/bin",
            "--ro-bind", "/etc/alternatives", "/etc/alternatives",
            "--chdir", str(root),
            "/bin/sh", "-uc", code]
    return run(args, env={"PATH": "/bin", "LC_ALL": "C"})


class ConfigTree:
    def __init__(self, root, profile, lang, generated):
        self.root = root
        self.profile = profile
        self.lang = lang
        repo = DEPS / profile.repo
        self.script = (repo / ".shell/fix_config.sh").read_text()
        settings = (repo / ".shell/0.sh").read_text()
        config_path = re.search(r'^MOD_CONF="([^"]+)"$', settings, re.M)[1]
        self.config = root / config_path.lstrip("/")
        self.data = self.config / "mod_data"
        self.mod = self.config / "mod"
        self.target = root / "usr/data/zmod/zmod"
        self.target.mkdir(parents=True)
        self.translated = self.target / "translate" / lang
        shutil.copytree(repo / "translate" / lang, self.translated)
        # Конфиги из текущей версии base имеют приоритет над релизными.
        shutil.copytree(generated / lang, self.translated, dirs_exist_ok=True)
        shutil.copytree(repo / "KAMP", self.target / "KAMP")
        for name in ("shell.cfg", "moonraker.conf"):
            shutil.copy2(repo / name, self.target / name)
        for theme in (".theme", ".fluidd-theme"):
            shutil.copytree(repo / ".shell" / theme, self.target / ".shell" / theme)
        if profile.repo == "z_c5pro":
            enabled = root / "usr/data/nginx/sites-enabled"
            available = root / "usr/data/nginx/sites-available"
            enabled.mkdir(parents=True)
            available.mkdir()
            (available / "mainsail").touch()
        auto_run = root / "opt/auto_run.sh"
        auto_run.parent.mkdir(parents=True, exist_ok=True)
        auto_run.write_text(f"MACHINE={profile.machine}\n")
        family = FAMILIES[profile.repo]
        firmware = FIRMWARE_CONFIG / ("creator5pro" if family == "c5pro" else family)
        shutil.copytree(firmware, self.config, dirs_exist_ok=True)
        self.data.mkdir()
        for name in ("user.cfg", "plugins.cfg", "nozzle.cfg"):
            (self.data / name).write_text("")
        (self.data / "lang.cfg").write_text(f"[zmod]\nlanguage: {lang}\n")
        (self.data / "user.cfg").write_text(
            "[gcode_macro _USER_START_PRINT]\ngcode: TEST_AFTER_START\n")
        self.printer = self.config / "printer.cfg"
        self.hardware = self.config / "printer.base.cfg"
        self.settings = settings.replace(f'MOD_CONF="{config_path}"',
                                         f'MOD_CONF="{self.config}"')
        self.settings += f'\nPRINTER_CFG="{self.printer}"\nPRINTER_BASE="{self.hardware}"\n'
        stock_path = re.search(r'^KLIPPER_DIR="([^"]+)"$', settings, re.M)[1]
        self.stock = root / stock_path.lstrip("/")
        self.settings = self.settings.replace(f'KLIPPER_DIR="{stock_path}"',
                                              f'KLIPPER_DIR="{self.stock}"')
        self.settings += "NEED_REBOOT=0\n"
        self.check_link = fragment(self.script, "check_link()", "enable_zmod_ad5m()")

    def shell(self, code):
        paths = ("/usr/data/zmod/zmod", "/opt/auto_run.sh", "/usr/prog/config",
                 "/usr/data/nginx", "/opt/config/rw", "/usr/prog/PROGRAM/software",
                 "/opt/klipper/start.sh", "/opt/klipper/klippy", "/opt/config",
                 "/usr/data/zmod/klipper", "/usr/prog/klipper")
        code = re.sub("|".join(map(re.escape, paths)),
                      lambda match: str(self.root) + match[0], code)
        return isolated_sh(self.root, self.settings + self.check_link + code + "\n:")

    def set_mode(self, screen, new, motion):
        (self.data / "variables.cfg").write_text(
            f"[Variables]\ndisplay_off = {int(not screen)}\n"
            f"klippernew = {int(new and self.profile.repo != 'z_c5pro')}\n"
            f"klipper_c5 = {int(new and self.profile.repo == 'z_c5pro')}\n"
            f"motion_sensor = {motion}\n")
        self.create_links()
        config = fragment(self.script, "    # Удаление mainsail.cfg",
                          "    if [ -f ${MOD_CONF}/mod_data/mesh_data.cfg ]; then")
        self.shell(config)

    def create_links(self):
        links = fragment(self.script, "    mkdir -p ${MOD_CONF}/mod\n",
                         "    if ! [ -f ${MOD_CONF}/mod_data/user.moonraker.conf ]; then")
        self.shell(links)

    def c5_klipper_entrypoint(self, new):
        repo = DEPS / self.profile.repo / ".shell"
        installed = self.root / "usr/data/zmod/klipper/.git"
        if new:
            installed.mkdir(parents=True, exist_ok=True)
            (installed / "config").write_text(
                '[remote "origin"]\nurl = https://github.com/ghzserg/zmod_klipper_c5.git\n')
        elif installed.is_dir():
            shutil.rmtree(installed)
        startup = (repo / "patch_c5pro.sh").read_text()
        daemon = (repo / "klipperDaemon").read_text()
        choose_daemon = fragment(startup, 'if grep -q "klipper_c5 = 1"', "exit")
        choose_klipper = fragment(daemon, "KLIPPER=", "KLIPPER_CONF=")
        # Перехватываем только монтирование, затем проверяем выбор Python
        # в том же фрагменте klipperDaemon, который выполняет принтер.
        probe = """
mount() {
    [ "$1" = --bind ] &&
    [ "$2" = "${DAEMON_SOURCE}" ] &&
    [ "$3" = "${DAEMON_TARGET}" ] || exit 1
    daemon_mounted=1
}
"""
        code = ('DAEMON_SOURCE="/usr/data/zmod/zmod/.shell/klipperDaemon"\n'
                'DAEMON_TARGET="/usr/prog/klipper/klipperDaemon"\n'
                'daemon_mounted=0\n' + probe + choose_daemon +
                'if [ "$daemon_mounted" -eq 1 ]; then\n' + choose_klipper +
                'else\nKLIPPER=/usr/prog/klipper/klippy/klippy.py\nfi\nprintf "%s\\n" "$KLIPPER"')
        return Path(self.shell(code)).relative_to(self.root)

    def overlay_stock(self):
        repo = DEPS / self.profile.repo
        source = klipper_dir(self.profile, False)
        shutil.copytree(source, self.stock / "klippy", symlinks=True)
        for path in (repo / ".shell").glob("*.py"):
            shutil.copy2(path, self.target / ".shell" / path.name)
        if self.profile.repo == "z_ff5m":
            shutil.copy2(source.parent / "start.sh", self.stock)
            shutil.copy2(repo / ".shell/start.sh", self.target / ".shell")
        if self.profile.repo == "z_c5pro":
            # Версия снимка из FF определяет вариант virtual_sdcard.
            program = "usr/prog/PROGRAM/software"
            for version in (DEPS / "FF/stockc5pro" / program).glob("*/start.sh"):
                (self.root / program / version.parent.name).mkdir(parents=True)
            shutil.copytree(repo / ".shell/klipper", self.target / ".shell/klipper")
        version = fragment(self.script, "if [ ${C5PRO} -eq 1 ]; then VER_FF=",
                           "# Разблокировка")
        overlay = fragment(self.script, '    grep -q "zmod 1.1" ${KLIPPER_DIR}',
                           '    [ "$(tail -c1 ${PRINTER_BASE})" != "" ]')
        self.shell(version + overlay)
        if self.profile.repo == "z_ff5m":
            # На AD5M VirtualSD заменяется в start.sh, после fix_config.sh.
            # Выполняем только установочный фрагмент, без запуска Klipper.
            startup = fragment((self.stock / "start.sh").read_text(),
                               'if ! grep -q "zmod 1.1"',
                               '/opt/Python-3.7.11/bin/python3.7 /opt/klipper/klippy/klippy.py')
            self.shell(startup)
        return self.stock / "klippy"

    def load(self, directory):
        included = []
        config = KlipperHost(directory).read_config(self.printer, included)
        return config, included


class Macros:
    def __init__(self, config, profile, lang, new, directory, compiled_templates):
        self.config = config
        self.host = KlipperHost(directory)
        self.host.load_macros(config, compiled_templates)
        self.printer = self.host.status
        self.error = self.host.command_error
        self.variables = {
            "klippernew": int(new and profile.repo != "z_c5pro"),
            "klipper_c5": int(new and profile.repo == "z_c5pro"), "force_md5": 0,
        }
        p = self.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        low = (client["min_x"] + 10, client["min_y"] + 10)
        high = (client["max_x"] - 10, client["max_y"] - 10)
        p.update({
            "save_variables": {"variables": self.variables},
            "print_stats": {"state": "printing"},
            "pause_resume": {"is_paused": False},
            "virtual_sdcard": {"file_path": "3mf_print/regression.gcode"},
            "bed_mesh": {"profile_name": "auto",
                         "profiles": {"auto": {"mesh": True}},
                         "mesh_matrix": [[-0.1, 0.1], [0.0, 0.05]],
                         "probed_matrix": [[-0.1, 0.1], [0.0, 0.05]],
                         "mesh_min": low, "mesh_max": high},
            "configfile": {"config": {"zmod": {"language": lang}},
                           "settings": {
                               "printer": {k: float(config["printer"][k])
                                           for k in ("max_velocity", "max_accel",
                                                     "square_corner_velocity",
                                                     "max_accel_to_decel",
                                                     "minimum_cruise_ratio")
                                           if k in config["printer"]},
                               "probe": {"z_offset": 1.0},
                               "bed_mesh": {"mesh_min": low, "mesh_max": high,
                                            "probe_count": (5, 5)},
                               "gcode_macro line_purge": {},
                           }},
            "probe": {"last_z_result": 1.0, "last_probe_position": {"z": 0.0}},
            "toolhead": {"homed_axes": "", "extruder": ""},
            "gcode_move": {"gcode_position": {"z": 5.0}, "absolute_extrude": True},
            "temperature_sensor weightValue": {"temperature": 0.0},
            "zmod_color": {"active_tool_id": 0},
            "exclude_object": {"objects": []},
        })
        if config.has_section("heater_generic chamber_heater"):
            p["configfile"]["settings"]["heater_generic chamber_heater"] = {
                "max_temp": config.getfloat("heater_generic chamber_heater", "max_temp")}
        self.probe_offset = 0.0 if self.variables["klippernew"] else 1.0

    def render(self, name, **params):
        result = self.host.render(name, params)
        return [line.strip() for line in result.splitlines()
                if line.strip() and not line.lstrip().startswith((";", "#"))]

    def set_probe(self, delta):
        self.printer["probe"]["last_z_result"] = 1.0 + delta
        self.printer["probe"]["last_probe_position"]["z"] = delta


class MatrixContext:
    def __init__(self, work):
        self.work = work
        self.inventory = {}
        self.rendered = {}
        self.chained = {}
        self.compiled_templates = defaultdict(dict)
        self.revisions = {}
        for repo in FAMILIES:
            path = DEPS / repo
            if not (path / ".shell/fix_config.sh").is_file():
                raise AssertionError(f"Нет checkout {repo}/1.7: {path}")
        for repo in (*FAMILIES, *KLIPPER_REPOS, "zmod"):
            path = DEPS / repo
            revision = path / ".source-revision"
            sha = (revision.read_text().strip() if revision.is_file()
                   else run(["git", "rev-parse", "HEAD"], cwd=path))
            self.revisions[repo] = sha
            print(f"{repo}: {sha}", flush=True)
        for profile in PROFILES:
            for new in (False, True):
                directory = klipper_dir(profile, new)
                for name in ("configfile.py", "gcode.py", "extras/gcode_macro.py"):
                    if not (directory / name).is_file():
                        raise AssertionError(f"Нет исходного файла Klipper: {directory / name}")
        self.generated = prepare_sources(work)

    @lru_cache(maxsize=None)
    def config(self, profile, lang, screen, new):
        # Чистый конфиг для макросов, независимо от теста переходов.
        root = Path(tempfile.mkdtemp(dir=self.work))
        tree = ConfigTree(root, profile, lang, self.generated)
        tree.set_mode(screen, new, profile.motion)
        directory = klipper_dir(profile, new) if new else tree.overlay_stock()
        cfg, _ = tree.load(directory)
        key = (profile.name, lang, screen, new)
        self.inventory[key] = {section.split()[1].upper()
                               for section in cfg.sections()
                               if section.startswith("gcode_macro ")}
        return tree, cfg, directory


class MatrixCase(unittest.TestCase):
    SCENARIOS = (("default", {}),)

    def __init__(self, context, profile, lang, screen, new,
                 scenario="default", save_variables=None):
        super().__init__()
        self.scenario = scenario
        self.save_variables = deepcopy(save_variables or {})
        self.rendered = set()
        self.chained = set()
        self.observation = None
        self.context = context
        self.profile = profile
        self.lang = lang
        self.screen = screen
        self.new = new

    def __str__(self):
        return (f"{self.profile.name}/{self.lang}/"
                f"{'native' if self.screen else 'off'}/"
                f"{'new' if self.new else 'stock'}/{self.scenario}"
                f" {self.save_variables!r}")

    @contextmanager
    def expect_command_error(self, error, reason, macro=None):
        # Klipper оборачивает и ошибки Jinja/Python в CommandError.
        pattern = re.escape(reason) + r"$"
        if macro:
            pattern = (r"^Error evaluating 'gcode_macro " + re.escape(macro)
                       + r":gcode': .*CommandError: " + pattern)
        else:
            pattern = "^" + pattern
        if self.observation is not None:
            self.observation.add("expected_error", macro, reason)
        with self.assertLogs(level=logging.WARNING) as log:
            try:
                with self.assertRaisesRegex(error, pattern):
                    yield
                for record in log.records:
                    self.assertRegex(record.getMessage().rstrip(), pattern)
                    if record.exc_info:
                        self.assertIsInstance(record.exc_info[1], error)
                        self.assertEqual(str(record.exc_info[1]), reason)
                if macro:
                    self.assertTrue(any(record.levelno >= logging.ERROR
                                        and record.exc_info for record in log.records))
            except Exception as exc:
                exc.add_note("Перехваченный лог:\n" + "\n".join(log.output))
                raise
        # Шаблон проверен, даже если его ожидаемый результат — отказ.
        if macro:
            self.rendered.add(macro.upper())

    def macros(self):
        # Каждый тест получает независимое состояние и копию конфига.
        _, cfg, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        macro_source = (directory / "extras/gcode_macro.py").read_bytes()
        templates = self.context.compiled_templates[macro_source]
        m = Macros(deepcopy(cfg), self.profile, self.lang, self.new, directory, templates)
        m.variables.update(deepcopy(self.save_variables))
        m.host.rendered = self.rendered
        m.host.chained = self.chained
        if self.observation is not None:
            self.observation.add("runtime", [
                hashlib.sha256((directory / filename).read_bytes()).hexdigest()
                for filename in ("configfile.py", "gcode.py", "extras/gcode_macro.py")])
            self.observation.attach(m)
        return m
