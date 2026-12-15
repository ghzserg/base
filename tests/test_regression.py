"""Регрессионные проверки конфигураций и макросов Z-Mod без принтера."""
import configparser
import importlib.util
import itertools
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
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
                                       assert_no_pause=nullcontext)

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
        return self.scripts[0]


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


class Regression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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
        cls.workdir = tempfile.TemporaryDirectory(prefix="zmod-regression-")
        cls.addClassCleanup(cls.workdir.cleanup)
        cls.work = Path(cls.workdir.name)
        cls.generated = prepare_sources(cls.work)

    def check_links(self, tree):
        family = {"z_ff5m": "ff5m", "z_ad5x": "ad5x",
                  "z_c5pro": "c5pro"}[tree.profile.repo]
        expected = {"base.cfg": "base.cfg", "base_mod.cfg": "base_mod.cfg",
                    "base_display_off.cfg": "base_display_off.cfg",
                    "base_klippernew.cfg": "base_klippernew.cfg",
                    "client.cfg": "base_client.cfg",
                    "mod.cfg": family + "_mod.cfg",
                    "display_off.cfg": family + "_display_off.cfg",
                    "generic.cfg": family + "_generic.cfg",
                    "klippernew.cfg": family + "_klippernew.cfg",
                    family + "_config_native.cfg": family + "_config_native.cfg",
                    family + "_config_off.cfg": family + "_config_off.cfg"}
        if family == "ff5m":
            expected.update({
                "klipper11.cfg": ("ff5m_klipper11_pro.cfg"
                                  if tree.profile.machine == "Adventurer5MPro"
                                  else "ff5m_klipper11.cfg"),
                "ff5m_klipper11.cfg": "ff5m_klipper11.cfg",
                "switch_sensor.cfg": "ff5m_switch_sensor.cfg",
                "motion_sensor.cfg": "ff5m_motion_sensor.cfg",
                "switch_sensor_display_off.cfg": "ff5m_switch_sensor_display_off.cfg",
            })
        for name, target in expected.items():
            path = tree.mod / name
            self.assertTrue(path.is_symlink(), name)
            self.assertEqual(path.readlink(), tree.translated / target)
            self.assertTrue(path.is_file(), path)
        for name in ("shell.cfg", "moonraker.conf", "KAMP"):
            self.assertEqual((tree.mod / name).readlink(), tree.target / name)
            self.assertTrue((tree.mod / name).exists())
        for path in tree.mod.iterdir():
            self.assertTrue(path.is_symlink() and path.exists(), path)

    def check_mode(self, tree, screen, new, motion):
        includes = re.findall(r"^\[include (.*?)\]$", tree.printer.read_text(), re.M)
        self.assertEqual(includes.count("./mod/mod.cfg"), int(screen))
        self.assertEqual(includes.count("./mod/display_off.cfg"), int(not screen))
        self.assertEqual(includes.count("./mod/klippernew.cfg"), int(new))
        ad5m = tree.profile.repo == "z_ff5m"
        self.assertEqual(includes.count("./mod/klipper11.cfg"), int(ad5m and not new))
        for name, selected in {
            "motion_sensor.cfg": ad5m and motion,
            "switch_sensor.cfg": ad5m and not motion and screen,
            "switch_sensor_display_off.cfg": ad5m and not motion and not screen,
        }.items():
            self.assertEqual(includes.count("./mod/" + name), int(bool(selected)), name)
        for path in ("./mod_data/user.cfg", "./mod_data/plugins.cfg"):
            self.assertEqual(includes.count(path), 1)
        mode = "./mod/mod.cfg" if screen else "./mod/display_off.cfg"
        hardware = "printer.motor.cfg" if tree.profile.repo == "z_c5pro" else "printer.base.cfg"
        self.assertLess(includes.index(hardware), includes.index(mode))
        self.assertLess(includes.index(mode), includes.index("./mod_data/plugins.cfg"))
        self.assertLess(includes.index("./mod_data/plugins.cfg"),
                        includes.index("./mod_data/user.cfg"))
        if new or ad5m:
            klipper = "./mod/klippernew.cfg" if new else "./mod/klipper11.cfg"
            self.assertLess(includes.index(hardware), includes.index(klipper))
            self.assertLess(includes.index(klipper), includes.index(mode))
        self.assertNotIn("./mod/klipper13.cfg", includes)
        if new or not ad5m:
            self.assertIn("minimum_cruise_ratio:", tree.hardware.read_text())
            self.assertNotIn("max_accel_to_decel:", tree.hardware.read_text())
        else:
            self.assertIn("max_accel_to_decel:", tree.hardware.read_text())
            self.assertNotIn("minimum_cruise_ratio:", tree.hardware.read_text())

    def check_macros(self, cfg, profile, lang, screen, new):
        m = Macros(cfg, profile, lang, new)
        p = m.printer
        client = p["gcode_macro _CLIENT_VARIABLE"]
        self.assertEqual(client["ad5m"], profile.repo == "z_ff5m")
        self.assertEqual(client["ad5x"], profile.repo == "z_ad5x")
        self.assertEqual(client["c5pro"], profile.repo == "z_c5pro")
        self.assertEqual(p["gcode_macro _SCREEN"]["screen"], screen)
        self.assertEqual(p["gcode_macro START_PRINT"]["screen"], screen)
        for name in ("_KAMP_Settings", "_KAMP_BED_MESH_CALIBRATE",
                     "LINE_PURGE", "_SMART_PARK", "SAVE_ZMOD_DATA", "GET_ZMOD_DATA"):
            self.assertIn("gcode_macro " + name, cfg)

        start = m.render("START_PRINT", BED_TEMP=60, EXTRUDER_TEMP=210, FORCE_KAMP=1)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=zbed_temp VALUE=60.0", start)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=zextruder_temp VALUE=210.0", start)
        self.assertIn("SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=zforce_kamp VALUE=True", start)
        self.assertLess(start.index("_START_PRINT"), start.index("_USER_START_PRINT"))
        # Исполняем реальные присваивания из START_PRINT до вызова _START_PRINT.
        for line in start[:start.index("_START_PRINT")]:
            match = re.fullmatch(
                r"SET_GCODE_VARIABLE MACRO=_START_PRINT VARIABLE=(\w+) VALUE=(.*)",
                line)
            if match:
                m.host.set_variable("_START_PRINT", *match.groups())
        values = p["gcode_macro _START_PRINT"]
        self.assertEqual(values["zbed_temp"], 60.0)
        self.assertEqual(values["zextruder_temp"], 210.0)
        self.assertIs(values["zforce_kamp"], True)
        with self.assertRaises(m.error):
            m.host.set_variable("_START_PRINT", "zbed_temp", "not_a_literal")
        with self.assertRaises(m.error):
            m.host.set_variable("_START_PRINT", "unknown_variable", "1")
        self.assertEqual(p["gcode_macro _START_PRINT"], values)
        main = m.render("_START_PRINT")
        wait = next(line for line in main if line.startswith("_WAIT_TEMP "))
        self.assertLess(main.index("M140 S60.0"), main.index(wait))
        self.assertLess(main.index(wait), main.index("_RESTORE_MOTION_LIMITS"))
        self.assertIn("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0", m.render("_START_MESH"))
        m.host.set_variable("_START_PRINT", "zforce_kamp", "False")
        heating = m.render("_WAIT_TEMP", BED_TEMP=60, EXTRUDER_TEMP=210, T=0)
        bed = "TEMPERATURE_WAIT SENSOR=heater_bed MINIMUM=57.0 MAXIMUM=63.0"
        hotend = "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=208.0 MAXIMUM=212.0"
        self.assertLess(heating.index("M140 S60.0"), heating.index(bed))
        self.assertLess(heating.index(bed), heating.index(hotend))
        self.assertIn("SET_HEATER_TEMPERATURE HEATER=extruder TARGET=210.0", heating)
        if client["c5pro"]:
            self.assertIn("TEMPERATURE_WAIT SENSOR=extruder3 MINIMUM=208.0 MAXIMUM=212.0",
                          m.render("_WAIT_TEMP", BED_TEMP=60, EXTRUDER_TEMP=210, T=3))

        for state in ("printing", "paused"):
            p["print_stats"]["state"] = state
            p["pause_resume"]["is_paused"] = state == "paused"
            cancel = m.render("CANCEL_PRINT")
            self.assertIn("_BEFORE_CANCEL_PRINT", cancel)
            self.assertIn("_ZMOD_CANCEL_PREPARED", cancel)
            if screen:
                self.assertIn('RUN_SHELL_COMMAND CMD=zsend PARAMS="M26"', cancel)
                self.assertLess(cancel.index("_STOP"), cancel.index("CANCEL_PRINT_BASE"))
            else:
                self.assertLess(cancel.index("TURN_OFF_HEATERS"),
                                cancel.index("CANCEL_PRINT_BASE"))
        if screen:
            p["gcode_macro _CANCEL_PRINT"]["cancel_send"] = 1
            self.assertNotIn('RUN_SHELL_COMMAND CMD=zsend PARAMS="M26"',
                             m.render("CANCEL_PRINT"))
        stop = m.render("_STOP")
        for command in ("M140 S0", "M104 S0 T0", "TURN_OFF_HEATERS",
                        "_RESET_FAST_KAMP FROM=_STOP", "_RESET_SPEED"):
            self.assertIn(command, stop)
        if client["c5pro"]:
            for index in range(1, 4):
                self.assertIn(f"M104 S0 T{index}", stop)
        end = m.render("END_PRINT")
        self.assertIn("_STOP" if screen else "_COMMON_END_PRINT", end)
        self.assertIn("_USER_END_PRINT", end)

        for mode in range(5):
            m.variables["mesh_test"] = mode
            commands = m.render("_MESH_TEST")
            self.assertEqual("_MESH_PROBE" in commands, mode in (1, 2))
            self.assertEqual("_MESH_COMPARE" in commands, mode in (1, 2))
            self.assertEqual("_FIND_POINT" in commands, mode in (3, 4))
        m.variables["mesh_test"] = 1
        m.set_probe(0.0)
        self.assertFalse(any(c.startswith("KAMP ") for c in m.render("_MESH_COMPARE")))
        for delta in (-0.8, 0.8):
            m.set_probe(delta)
            with self.assertRaises(m.error):
                m.render("_MESH_COMPARE")
            m.variables["mesh_test"] = 2
            self.assertIn("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0",
                          m.render("_MESH_COMPARE"))
            m.variables["mesh_test"] = 1
        m.set_probe(0.1)
        m.variables["mesh_test"] = 3
        point = m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset)
        adjust = next(c for c in point if c.startswith("_SET_GCODE_OFFSET_FAST Z_ADJUST="))
        self.assertAlmostEqual(float(adjust.split("Z_ADJUST=")[1].split()[0]), 0.1)
        m.set_probe(0.8)
        with self.assertRaises(m.error):
            m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset)
        m.variables["mesh_test"] = 4
        self.assertIn("KAMP BED_TEMP=60.0 EXTRUDER_TEMP=210.0",
                      m.render("_TEST_POINT", X=20, Y=20, Z=m.probe_offset))

        # KAMP берётся из ветки конкретного принтера. Геометрия синтетическая,
        # размытие отключено, чтобы проверки не зависели от случайных чисел.
        kamp = p["gcode_macro _KAMP_Settings"]
        limits = p["configfile"]["settings"]["bed_mesh"]
        x, y = limits["mesh_min"]
        kamp.update(fast=True, fast_x_start=x + 20, fast_y_start=y + 20,
                    fast_x_end=x + 60, fast_y_end=y + 60,
                    mesh_margin=3.0, fuzz_amount=0.0)
        mesh = m.render("_KAMP_BED_MESH_CALIBRATE")
        line = next(c for c in mesh if c.startswith("_BED_MESH_CALIBRATE "))
        self.assertIn(f"mesh_min={x + 17.0},{y + 17.0}", line)
        self.assertIn(f"mesh_max={x + 63.0},{y + 63.0}", line)
        kamp["fast"] = False
        self.assertIn("SET_GCODE_VARIABLE MACRO=_KAMP_Settings VARIABLE=fast VALUE=0",
                      m.render("_SET_FAST_KAMP"))

        if profile.machine == "Creator5Pro" and not screen:
            self.assertEqual(m.render("M191", S=50, R=40),
                             ["_T_HEATER TEMP=50.0 WAIT=1 MIN_TEMP=40.0"])
            self.assertIn('TEMPERATURE_WAIT SENSOR="heater_generic chamber_heater" MINIMUM=40.0',
                          m.render("_T_HEATER", TEMP=50, WAIT=1, MIN_TEMP=40))
            with self.assertRaises(m.error):
                m.render("_T_HEATER", TEMP=50, WAIT=1, MIN_TEMP=60)

    def test_matrix(self):
        for profile, lang, screen, new in itertools.product(
                PROFILES, LANGS, (True, False), (False, True)):
            with self.subTest(profile=profile.name, lang=lang, native_screen=screen,
                              klipper="new" if new else "stock"):
                with tempfile.TemporaryDirectory(dir=self.work) as path:
                    tree = ConfigTree(Path(path), profile, lang, self.generated)
                    self.check_links(tree)
                    tree.set_mode(screen, new, profile.motion)
                    self.check_mode(tree, screen, new, profile.motion)
                    # Меняем каждый параметр отдельно, затем все вместе и обратно.
                    other_motion = 1 - profile.motion if profile.repo == "z_ff5m" else 0
                    modes = [(not screen, new, profile.motion),
                             (screen, not new, profile.motion)]
                    if profile.repo == "z_ff5m":
                        modes.append((screen, new, other_motion))
                    modes.append((not screen, not new, other_motion))
                    for mode in modes:
                        with self.subTest(transition=mode):
                            tree.set_mode(*mode)
                            self.check_mode(tree, *mode)
                            self.check_links(tree)
                            tree.set_mode(screen, new, profile.motion)
                            self.check_mode(tree, screen, new, profile.motion)
                    # Восстановление после обновления со старыми include и дублями.
                    contents = tree.printer.read_text()
                    if new:
                        contents = contents.replace("./mod/klippernew.cfg",
                                                    "./mod/klipper13.cfg")
                    contents += ("[include ./mod_data/user.cfg]\n"
                                 "[include ./mod_data/plugins.cfg]\n")
                    tree.printer.write_text(contents)
                    tree.set_mode(screen, new, profile.motion)
                    self.check_mode(tree, screen, new, profile.motion)
                    # Повторный выбор ссылок должен исправлять устаревшую цель.
                    link = tree.mod / "base.cfg"
                    link.unlink()
                    link.symlink_to(tree.translated / "base_mod.cfg")
                    tree.create_links()
                    self.check_links(tree)
                    before = tree.printer.read_bytes(), tree.hardware.read_bytes()
                    tree.set_mode(screen, new, profile.motion)
                    self.assertEqual(before, (tree.printer.read_bytes(),
                                              tree.hardware.read_bytes()))
                    cfg = tree.load(new)
                    self.check_macros(cfg, profile, lang, screen, new)
                    print(f"OK {profile.name}/{lang}/"
                          f"{'native' if screen else 'off'}/"
                          f"{'new' if new else 'stock'} ({klipper_dir(profile, new).relative_to(DEPS)})",
                          flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
