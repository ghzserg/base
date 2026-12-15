"""Общий стенд регрессионных тестов Z-Mod."""
import ast
import configparser
import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace


BASE = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("ZMOD_TEST_DEPS", BASE / ".test-deps")).resolve()
LANGS = tuple(os.environ.get("ZMOD_TEST_LANGS", "en,ru").split(","))
GENERATOR_PYTHON = os.environ.get("ZMOD_GENERATOR_PYTHON", "python3.12")
REPOS = ("z_ff5m", "z_ad5x", "z_c5pro")
STOCK = {
    "z_ff5m": "stock/opt/klipper/klippy",
    "z_ad5x": "stock5x/usr/prog/klipper/klippy",
    "z_c5pro": "stockc5pro/usr/prog/klipper/klippy",
}
KLIPPER_REPOS = ("FF", "zmod_klipper", "zmod_klipper_c5")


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
    """Тестовая замена оборудования и регистрации команд, не макродвижка."""

    def __init__(self, directory):
        self.configfile = load_module(directory, "configfile.py")
        self.gcode = load_module(directory, "gcode.py")
        self.macro = load_module(directory, "extras/gcode_macro.py")
        self.status = {}
        self.objects = {}
        self.scripts = []
        self.rendered = set()
        self.chained = set()
        self.trace = []
        self.command_error = self.gcode.CommandError
        self.config_error = configparser.Error
        self.dispatch = SimpleNamespace(
            error=self.command_error,
            register_command=lambda *args, **kwargs: None,
            register_mux_command=lambda *args, **kwargs: None,
            is_traditional_gcode=lambda cmd:
                self.gcode.GCodeDispatch.is_traditional_gcode(None, cmd),
            respond_info=lambda *args, **kwargs: None,
            respond_raw=lambda *args, **kwargs: None,
            run_script_from_command=self.scripts.append,
        )
        self.objects["gcode"] = self.dispatch
        self.reactor = SimpleNamespace(monotonic=lambda: 0.,
                                       assert_no_pause=nullcontext,
                                       mutex=nullcontext)

    def lookup_object(self, name, default=None):
        if name in self.objects:
            return self.objects[name]
        if name in self.status:
            return SimpleNamespace(get_status=lambda eventtime: self.status[name])
        return default

    def lookup_objects(self):
        return [(name, self.lookup_object(name))
                for name in set(self.objects) | set(self.status)]

    def get_reactor(self):
        return self.reactor

    def register_event_handler(self, *args):
        pass

    def get_start_args(self):
        return {}

    def send_event(self, *args):
        pass

    def load_object(self, config, name):
        return self.objects[name]

    def invoke_shutdown(self, message):
        raise self.command_error(message)

    def read_config(self, path):
        # В Klipper 14 read_config не обрабатывает include; используем его
        # штатный ConfigFileReader. У родных версий — PrinterConfig.
        if hasattr(self.configfile, "ConfigFileReader"):
            reader = self.configfile.ConfigFileReader()
            return reader.build_fileconfig_with_includes(
                reader.read_config_file(str(path)), str(path))
        return self.configfile.PrinterConfig(self).read_config(str(path)).fileconfig

    def section(self, config, section):
        return self.configfile.ConfigWrapper(self, config, {}, section)

    def load_macros(self, config):
        engine = self.macro.PrinterGCodeMacro(self.section(config, "printer"))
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
        macro = self.objects["gcode_macro " + name]
        params = {key: str(value) for key, value in params.items()}
        line = " ".join([name] + [f"{key}={value}" for key, value in params.items()])
        command = self.gcode.GCodeCommand(self.dispatch, name, line, params, False)
        self.scripts.clear()
        macro.cmd(command)
        if len(self.scripts) != 1:
            raise AssertionError(f"{name}: ожидался один результат макроса")
        self.rendered.add(name.upper())
        return self.scripts[0]

    def execute(self, script, external=(), boundaries=()):
        # Реальный разбор G-code; неизвестные команды запрещены.
        # Аппаратные команды и явно выбранные границы сценария только записываются.
        dispatch = self.gcode.GCodeDispatch(self)
        dispatch.gcode_handlers = {}
        macros = {obj.alias: obj for name, obj in self.objects.items()
                  if name.startswith("gcode_macro ")}
        self.trace = []

        def command(gcmd):
            name = gcmd.get_command()
            line = gcmd.get_commandline()
            if name in boundaries:
                self.trace.append(("boundary", name, line))
            elif name == "SET_GCODE_VARIABLE":
                dispatch._get_extended_params(gcmd)
                self.trace.append(("variable", name, line))
                self.set_variable(gcmd.get("MACRO"), gcmd.get("VARIABLE"),
                                  gcmd.get("VALUE"))
            elif name == "SAVE_VARIABLE":
                dispatch._get_extended_params(gcmd)
                self.trace.append(("save", name, line))
                try:
                    value = ast.literal_eval(gcmd.get("VALUE"))
                except (ValueError, SyntaxError) as exc:
                    raise gcmd.error(str(exc))
                self.status["save_variables"]["variables"][gcmd.get("VARIABLE")] = value
            elif name in macros:
                if not dispatch.is_traditional_gcode(name):
                    dispatch._get_extended_params(gcmd)
                self.trace.append(("macro", name, line))
                macros[name].cmd(gcmd)
                self.chained.add(name)
            elif name in external:
                self.trace.append(("external", name, line))
            else:
                raise gcmd.error("Неизвестная команда стенда: " + line)

        def run_script(commands):
            commands = [line for line in commands.splitlines()
                        if line.strip() and not line.lstrip().startswith(("#", ";"))]
            dispatch._process_commands(commands, need_ack=False)

        dispatch.cmd_default = command
        previous = self.dispatch.run_script_from_command
        self.dispatch.run_script_from_command = run_script
        try:
            run_script(script)
        finally:
            self.dispatch.run_script_from_command = previous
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
    output = work / "translate"
    run([GENERATOR_PYTHON, "make_config_macros.py"], cwd=source / "csv")
    for lang in LANGS:
        run([GENERATOR_PYTHON, "translate.py", f"{lang}.csv",
             str(output) + "/"], cwd=source / "csv")
        if not (output / lang / "base.cfg").is_file():
            raise AssertionError(f"Не сгенерированы конфиги {lang}")
    return output


class ConfigTree:
    def __init__(self, root, profile, lang, generated):
        self.root = root
        self.profile = profile
        self.lang = lang
        repo = DEPS / profile.repo
        self.script = (repo / ".shell/fix_config.sh").read_text()
        settings = (repo / ".shell/0.sh").read_text()
        self.env = os.environ.copy()
        for key in ("AD5M", "AD5X", "C5PRO", "MOD_CONF"):
            match = re.search(rf'^{key}=(.+)$', settings, re.M)
            self.env[key] = match.group(1).strip("\"'")
        self.config = root / self.env["MOD_CONF"].lstrip("/")
        self.data = self.config / "mod_data"
        self.mod = self.config / "mod"
        self.data.mkdir(parents=True)
        self.mod.mkdir()
        self.target = root / "usr/data/zmod/zmod"
        self.target.mkdir(parents=True)
        self.translated = self.target / "translate" / lang
        shutil.copytree(repo / "translate" / lang, self.translated)
        # Конфиги из текущей версии base имеют приоритет над релизными.
        shutil.copytree(generated / lang, self.translated, dirs_exist_ok=True)
        shutil.copytree(repo / "KAMP", self.target / "KAMP")
        for name in ("shell.cfg", "moonraker.conf"):
            shutil.copy2(repo / name, self.target / name)
        auto_run = root / "opt/auto_run.sh"
        auto_run.parent.mkdir(parents=True, exist_ok=True)
        auto_run.write_text(f"MACHINE={profile.machine}\n")
        for name in ("user.cfg", "plugins.cfg", "nozzle.cfg"):
            (self.data / name).write_text("")
        (self.data / "lang.cfg").write_text(f"[zmod]\nlanguage: {lang}\n")
        self.printer = self.config / "printer.cfg"
        self.hardware = self.config / "printer.base.cfg"
        # Только минимальные аппаратные данные, не копия заводской прошивки.
        self.hardware.write_text("[printer]\nmax_accel_to_decel: 5000\n"
                                 "max_velocity: 300\nmax_accel: 5000\n"
                                 "square_corner_velocity: 5\n")
        includes = "[include printer.base.cfg]\n# Конфигурация принтера\n"
        if profile.repo == "z_c5pro":
            (self.config / "printer.motor.cfg").write_text("")
            includes += "[include printer.motor.cfg]\n"
        self.printer.write_text(includes)
        self.env.update(MOD_CONF=str(self.config), ZLANG=lang,
                        PRINTER_CFG=str(self.printer),
                        PRINTER_BASE=str(self.hardware), SANDBOX=str(root),
                        NEED_REBOOT="0")
        self.create_links()

    def create_links(self):
        # Используем команды выбора ссылок из fix_config.sh, но не запускаем
        # сам загрузочный скрипт, удаление файлов, службы и другие операции ОС.
        block = fragment(self.script,
                         "    check_link ${MOD_CONF}/mod/shell.cfg",
                         "    if ! [ -f ${MOD_CONF}/mod_data/user.moonraker.conf ]; then")
        lines = []
        for raw in block.splitlines():
            line = raw.strip()
            if re.fullmatch(r"if \[ \$\{(AD5M|AD5X|C5PRO)\} -eq 1 \]; then", line):
                lines.append(line)
            elif line == "fi":
                lines.append(line)
            elif "check_link ${MOD_CONF}/mod/" in line:
                if not (line.startswith("check_link ") or
                        line.startswith("grep -q '^MACHINE=Adventurer5MPro$' ")):
                    raise AssertionError(f"Неизвестный выбор ссылки: {line}")
                lines.append(line)
            elif line.startswith(("if ", "elif ", "else")):
                raise AssertionError(f"Новый условный блок ссылок: {line}")
        commands = "\n".join(lines)
        for path in ("/usr/data/zmod/zmod", "/opt/auto_run.sh"):
            commands = commands.replace(path, str(self.root / path.lstrip("/")))
        # check_link заменён тестовой реализацией: только ссылки в SANDBOX.
        stub = r'''
check_link() {
    case "$1" in "$SANDBOX"/*) ;; *) return 1;; esac
    case "$2" in "$SANDBOX"/*) ;; *) return 1;; esac
    ln -sfn -- "$2" "$1"
}
'''
        run(["bash", "-uc", stub + commands + "\n:"], env=self.env, cwd=self.root)

    def set_mode(self, screen, new, motion):
        (self.data / "variables.cfg").write_text(
            f"[Variables]\ndisplay_off = {int(not screen)}\n"
            f"klippernew = {int(new)}\nmotion_sensor = {motion}\n")
        # Исполняем реальные блоки выбора include в тестовом каталоге.
        # Ни fix_config.sh целиком, ни команды управления оборудованием не вызываются.
        code = fragment(self.script, "    # Удаление 2+ mod_data/user.cfg",
                        "    # Перенос heater_bed")
        code += fragment(self.script, "    # klippernew FIX",
                         '    [ "$(tail -c1 ${PRINTER_BASE})" != "" ]')
        run(["bash", "-uc", code + "\n:"], env=self.env, cwd=self.root)

    def load(self, new):
        return KlipperHost(klipper_dir(self.profile, new)).read_config(self.printer)


class Macros:
    def __init__(self, config, profile, lang, new):
        self.config = config
        self.host = KlipperHost(klipper_dir(profile, new))
        self.host.load_macros(config)
        self.printer = self.host.status
        self.error = self.host.command_error
        self.variables = {"klippernew": int(new), "force_md5": 0}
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
        if profile.machine == "Creator5Pro":
            p["configfile"]["settings"]["heater_generic chamber_heater"] = {
                "max_temp": 65.0}
        self.probe_offset = 0.0 if new else 1.0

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
        for repo in REPOS:
            path = DEPS / repo
            if not (path / ".shell/fix_config.sh").is_file():
                raise AssertionError(f"Нет checkout {repo}/1.7: {path}")
            print(f"{repo}: {run(['git', 'rev-parse', 'HEAD'], cwd=path)}", flush=True)
        for repo in KLIPPER_REPOS:
            path = DEPS / repo
            print(f"{repo}: {run(['git', 'rev-parse', 'HEAD'], cwd=path)}", flush=True)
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
        cfg = tree.load(new)
        key = (profile.name, lang, screen, new)
        self.inventory[key] = {section.split()[1].upper()
                               for section in cfg.sections()
                               if section.startswith("gcode_macro ")}
        return cfg


class MatrixCase(unittest.TestCase):
    SCENARIOS = (("default", {}),)

    def __init__(self, context, profile, lang, screen, new,
                 scenario="default", save_variables=None):
        super().__init__()
        self.scenario = scenario
        self.save_variables = dict(save_variables or {})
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

    def macros(self):
        # Каждый тест получает независимое состояние и копию конфига.
        cfg = self.context.config(self.profile, self.lang, self.screen, self.new)
        m = Macros(deepcopy(cfg), self.profile, self.lang, self.new)
        m.variables.update(self.save_variables)
        key = (self.profile.name, self.lang, self.screen, self.new)
        m.host.rendered = self.context.rendered.setdefault(key, set())
        m.host.chained = self.context.chained.setdefault(key, set())
        return m
