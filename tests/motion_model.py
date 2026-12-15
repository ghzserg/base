"""Граница физического движения для настоящего gcode_move."""
import math
from collections import namedtuple

from harness import load_module


# Coord в новых Klipper принимает один iterable, в старых — четыре
# аргумента. Состояние физической модели одинаково в обеих версиях.
Position = namedtuple("Position", "x y z e")


class MotionModel:
    def __init__(self, m, directory, position):
        self.host = host = m.host
        self.position = list(position)
        self.moves = []
        self.status = m.printer["toolhead"]
        self.status.update(homed_axes="xyz", extruder="extruder")
        host.objects["toolhead"] = self
        module = load_module(directory, "extras/gcode_move.py")
        self.gcode_move = module.load_config(host.section(m.config, "gcode_move"))
        host.objects["gcode_move"] = self.gcode_move

        # Сохраняем штатные rename_existing, в том числе SAVE_GCODE_STATE.
        for callback in host.handlers["klippy:connect"]:
            owner = getattr(callback, "__self__", None)
            if getattr(owner, "alias", None) in ("SAVE_GCODE_STATE", "SET_GCODE_OFFSET"):
                callback()
        self.gcode_move._handle_ready()

    def get_position(self):
        return list(self.position)

    def get_status(self, eventtime):
        self.status["position"] = Position(*self.position)
        return self.status

    def move(self, position, speed):
        assert len(position) == 4 and all(math.isfinite(v) for v in position)
        assert math.isfinite(speed) and speed > 0
        self.position = list(position)
        self.moves.append((tuple(position), speed))
