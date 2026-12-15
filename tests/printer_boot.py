"""Запуск макросов инициализации в виртуальном времени."""
import configparser
import json
from types import SimpleNamespace
from unittest.mock import patch

from harness import DEPS, load_module


class PrinterClock:
    NOW = 0.
    NEVER = float("inf")

    def __init__(self):
        self.now = 0.
        self.timers = []

    def monotonic(self):
        return self.now

    def register_timer(self, callback, wake=NEVER):
        timer = SimpleNamespace(callback=callback, wake=wake)
        self.timers.append(timer)
        return timer

    def unregister_timer(self, timer):
        self.timers.remove(timer)

    def update_timer(self, timer, wake):
        timer.wake = wake

    def register_callback(self, callback):
        def run(eventtime):
            callback(eventtime)
            return self.NEVER
        return self.register_timer(run, self.NOW)

    def bind(self, reactor):
        for name in ("NOW", "NEVER", "monotonic", "register_timer", "unregister_timer",
                     "update_timer", "register_callback", "pause"):
            setattr(reactor, name, getattr(self, name))
        reactor.register_async_callback = self.register_callback

    def pause(self, wake):
        self.now = max(wake, self.now)
        return self.now

    def advance(self, until):
        for _ in range(1000):
            timer = min(self.timers, key=lambda timer: timer.wake, default=None)
            if timer is None or timer.wake > until:
                self.now = max(until, self.now)
                return
            self.now = max(self.now, timer.wake)
            timer.wake = timer.callback(self.now)
        raise AssertionError("Таймеры не завершились в пределах тестового шага")


def seed_variables(tree, variables_file, values):
    variables = configparser.ConfigParser(interpolation=None)
    variables.read(tree.data / "variables.cfg")
    for name, value in values.items():
        variables.set("Variables", name, repr(value))
    with variables_file.open("w") as output:
        variables.write(output)


def load_persistent_state(m, tree, directory, variables_file, new):
    host, cfg = m.host, m.config
    host.objects["aio_executor"] = SimpleNamespace(
        allocate_executor=lambda _: SimpleNamespace(
            submit=lambda func, *args, **kwargs: func(*args, **kwargs), wrap_obj=lambda obj: obj))
    cfg.set("save_variables", "filename", str(variables_file))
    save_module = load_module(directory, "extras/save_variables.py")
    host.objects["save_variables"] = save_module.load_config(host.section(cfg, "save_variables"))
    mod_dir = DEPS / tree.profile.repo / ".shell" if new else directory / "extras"
    zmod = load_module(mod_dir, "zmod.py")
    host.objects["zmod"] = zmod.load_config(host.section(cfg, "zmod"))
    return zmod


def boot_printer(m, directory, native_file, zmod, hardware, duration):
    host, cfg = m.host, m.config
    dispatch = host.dispatch
    native_file.write_text(json.dumps({"leftExtruderOffset": {"zProbeOffset": 0.125}}))
    m.printer["mcu"] = {"mcu_version": "test"}
    settings = m.printer["configfile"]["settings"]
    settings.update({section.lower(): settings.get(section.lower(), {})
                     for section in cfg.sections() if section.startswith("gcode_macro ")})
    settings["virtual_sdcard"] = {"path": host.objects["virtual_sdcard"].sdcard_dirname + "/"}

    # Аппаратные реализации, которые вызываются при старте и предварительной
    # подготовке экрана. Макросы с rename_existing подключаются штатно.
    commands = ("RUN_SHELL_COMMAND", "RESPOND", "ZCONTROL_Z", "UPDATE_FF_OFFSET",
                "SET_FILAMENT_SENSOR", "SET_LED", "BED_MESH_CLEAR", "BED_MESH_PROFILE",
                "SET_GCODE_OFFSET", "_T_INFO", "PLAY_MIDI")
    aliases = {"SET_FILAMENT_SENSOR", "SET_LED", "BED_MESH_CLEAR",
               "BED_MESH_PROFILE", "SET_GCODE_OFFSET"}
    for name in commands:
        if name not in dispatch.ready_gcode_handlers:
            dispatch.register_command(name, hardware)
    for callback in host.handlers["klippy:connect"]:
        macro = callback.__self__
        if (getattr(macro, "alias", None) in aliases
                and macro.rename_existing not in dispatch.ready_gcode_handlers):
            callback()

    clock = PrinterClock()
    clock.bind(host.reactor)
    delayed = load_module(directory, "extras/delayed_gcode.py")
    timers = {}
    for section in cfg.sections():
        if section.startswith("delayed_gcode "):
            timer = delayed.load_config_prefix(host.section(cfg, section))
            timers[timer.name] = timer
    with (patch.object(zmod, "FFCONFIG1", str(native_file)),
          patch.object(zmod, "FFCONFIG2", str(native_file))):
        host.send_event("klippy:ready")
        start = timers["start_led"].timer_handler
        if start.wake != duration:
            raise AssertionError(f"start_led: ожидается {duration}, получено {start.wake}")
        clock.advance(duration - 0.001)
        if m.host.objects["gcode_macro SET_LED"].variables["allowed"]:
            raise AssertionError("Подсветка разблокирована до start_led")
        clock.advance(duration)
        if start.wake != clock.NEVER:
            raise AssertionError("start_led должен завершиться после одного запуска")
    return clock, timers
