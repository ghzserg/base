"""Исключение объектов и очередь PWM на C5 / C5 Pro."""
import ast
import importlib
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import MatrixCase, load_module
from printer_boot import PrinterClock


class ExcludedFansTest(MatrixCase):
    SCENARIOS = (("same_speed", {}), ("alternating", {}), ("stop", {}))

    def runTest(self):
        if self.profile.repo != "z_c5pro":
            self.skipTest("Очередь PWM проверяется на C5/C5 Pro")
        _, _, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        m = self.macros()
        host = m.host
        clock = PrinterClock()
        clock.bind(host.reactor)
        dispatch = host.dispatch
        # Используем реальный метод ToolHead без импорта C-helper и MCU.
        source = directory / "toolhead.py"
        tree = ast.parse(source.read_text(), filename=str(source))
        toolhead_class = next(node for node in tree.body
                              if isinstance(node, ast.ClassDef) and node.name == "ToolHead")
        method = next(node for node in toolhead_class.body
                      if isinstance(node, ast.FunctionDef)
                      and node.name == "register_lookahead_callback")
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)

        position = [20., 20., 5., 0.]
        moves = []
        last_move = None
        pwm = {}
        mcu = SimpleNamespace(is_fileoutput=lambda: False,
                              estimated_print_time=lambda eventtime: eventtime)

        def physical_move(newpos, speed):
            nonlocal last_move
            position[:] = newpos
            last_move = SimpleNamespace(timing_callbacks=[])
            moves.append(last_move)

        toolhead = SimpleNamespace(
            lookahead=SimpleNamespace(get_last=lambda: last_move),
            get_last_move_time=lambda: clock.now + .25,
            get_extruder=lambda: SimpleNamespace(get_name=lambda: "extruder"),
            get_position=lambda: list(position), move=physical_move,
            get_status=lambda _: m.printer["toolhead"],
        )
        toolhead.register_lookahead_callback = (
            namespace["register_lookahead_callback"].__get__(toolhead))

        def set_transform(transform, force=False):
            previous = gcode_move.transform
            gcode_move.transform = transform
            return previous

        gcode_move = SimpleNamespace(transform=toolhead, set_move_transform=set_transform,
                                     reset_last_position=lambda: None,
                                     get_status=lambda _: m.printer["gcode_move"])
        host.objects.update(toolhead=toolhead, gcode_move=gcode_move,
                            tuning_tower=SimpleNamespace(is_active=lambda: False))

        def setup_pin(kind, pin):
            self.assertEqual(kind, "pwm")
            events = pwm.setdefault(pin, [])
            return SimpleNamespace(
                setup_max_duration=lambda *_: None, setup_cycle_time=lambda *_: None,
                setup_start_value=lambda *_: None, get_mcu=lambda: mcu,
                set_pwm=lambda when, value: events.append((when, value)),
            )

        host.objects["pins"] = SimpleNamespace(setup_pin=setup_pin)
        # Отдельный пакет для каждой реализации: относительные импорты fan.py
        # и fan_generic.py должны загружать именно установленный Klipper.
        package = ModuleType("test_c5_fans")
        package.__path__ = [str(directory / "extras")]
        with patch.dict(sys.modules, {package.__name__: package}):
            generic = importlib.import_module(package.__name__ + ".fan_generic")
            names = ("fanM106", "chamber_fan")
            fans = {}
            for name in names:
                section = "fan_generic " + name
                fans[name] = generic.load_config_prefix(host.section(m.config, section))
                host.objects[section] = fans[name]
            exclude = load_module(directory, "extras/exclude_object.py").load_config(
                host.section(m.config, "exclude_object"))
            host.objects["exclude_object"] = exclude
            for callback in host.handlers["klippy:connect"]:
                owner = callback.__self__
                if owner is exclude or getattr(owner, "alias", None) == "SET_FAN_SPEED":
                    callback()
            dispatch._handle_ready()
            run = dispatch.run_script_from_command

            def drain():
                nonlocal last_move
                when = toolhead.get_last_move_time()
                for move in moves:
                    for callback in move.timing_callbacks:
                        callback(when)
                    move.timing_callbacks.clear()
                last_move = None
                return when

            run("M106 P0 S100\nM106 P3 S100")
            drain()
            clock.pause(clock.now + 1.)
            run("EXCLUDE_OBJECT_DEFINE NAME=KEEP\nEXCLUDE_OBJECT_DEFINE NAME=SKIP\n"
                "EXCLUDE_OBJECT NAME=SKIP\nEXCLUDE_OBJECT_START NAME=KEEP")
            for i in range(5):
                gcode_move.transform.move([21. + i, 20., 5., i + 1.], 40.)
            self.assertEqual(exclude.initial_extrusion_moves, 0)
            run("EXCLUDE_OBJECT_END NAME=KEEP\nEXCLUDE_OBJECT_START NAME=SKIP")
            before = len(moves)
            counts = {name: len(pwm[m.config.get("fan_generic " + name, "pin")])
                      for name in names}
            for i in range(2000):
                speed = 64 if self.scenario == "same_speed" or i % 2 == 0 else 192
                run(f"M106 P0 S{speed}\nM106 P3 S{255 - speed}")
                gcode_move.transform.move([30. + i % 2, 20., 5., 6. + i], 40.)
                clock.pause(clock.now + .001)
            self.assertEqual(len(moves), before, "Движения исключённого объекта выполнены")
            queued = sum(len(move.timing_callbacks) for move in moves)
            if self.scenario == "stop":
                # Реальный макрос выключения вентиляторов и событие сброса SD.
                # Полная цепочка CANCEL_PRINT проверяется группой execution.
                run("_STOP_FAN")
                host.send_event("virtual_sdcard:reset_file")
                expected = (0., 0.)
            else:
                run("EXCLUDE_OBJECT_END NAME=SKIP\nEXCLUDE_OBJECT_START NAME=KEEP")
                gcode_move.transform.move([40., 20., 5., 2006.], 40.)
                expected = (speed / 255., (255 - speed) / 255.)
            when = drain()
            for name, value in zip(names, expected):
                fan = fans[name].fan
                events = pwm[m.config.get("fan_generic " + name, "pin")][counts[name]:]
                delay = max((time - when for time, _ in events), default=0.)
                print(f"{name}: callbacks={queued}, PWM={len(events)}, delay={delay:.3f}s",
                      flush=True)
                with self.subTest(fan=name):
                    self.assertAlmostEqual(fan.last_fan_value, value * fan.max_power)
                    self.assertLessEqual(len(events), 6, "Накопление PWM исключённого объекта")
                    self.assertLessEqual(delay, 1., "Отложенное управление вентилятором")
