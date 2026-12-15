"""Граница доков C5: датчики меняются от движения и защёлки."""
from motion_model import MotionModel


class DockMotionModel(MotionModel):
    def __init__(self, m, directory, docks):
        self.docks = docks
        self.home = ["PRESSED"] * 4
        self.grab = ["RELEASED"] * 4
        self.latched = None
        self.events = []
        self.fail_grab = 0
        self.fail_release = False
        super().__init__(m, directory, (130., 130., 12., 0.))

    def at_dock(self):
        for tool, (x, y) in enumerate(self.docks):
            if abs(self.position[0] - x) < .01 and abs(self.position[1] - y) < .01:
                return tool
        return None

    def move(self, position, speed):
        super().move(position, speed)
        if self.latched is not None:
            self.home[self.latched] = ("PRESSED" if self.at_dock() == self.latched
                                       else "RELEASED")

    def motor(self, gcmd):
        name = gcmd.get_command()
        dock = self.at_dock()
        if name == "MOTOR_GRAB":
            assert dock is not None and self.latched is None
            self.events.append(("grab", dock))
            if self.fail_grab:
                self.fail_grab -= 1
                return
            assert self.home[dock] == "PRESSED"
            self.latched = dock
            self.grab[dock] = "PRESSED"
        elif name == "MOTOR_RELEASE":
            assert dock is not None
            self.events.append(("release", dock))
            if self.latched is None:
                # После неудачного захвата контроллер сбрасывает защёлку.
                return
            assert dock == self.latched and self.home[dock] == "PRESSED"
            self.grab[dock] = "RELEASED"
            if self.fail_release:
                self.home[dock] = "RELEASED"
            self.latched = None
