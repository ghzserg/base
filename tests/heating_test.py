"""Ожидание нагрева стола и экструдеров."""
from harness import MatrixCase


class HeatingTest(MatrixCase):
    def runTest(self):
        m = self.macros()
        client = m.printer["gcode_macro _CLIENT_VARIABLE"]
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
