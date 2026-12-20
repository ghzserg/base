"""Контракт feature для всех реально установленных вариантов VirtualSD."""
import io
from unittest.mock import Mock


def check_sd_feature(case, module):
    class CommandError(Exception):
        pass

    config = Mock()
    config.get.return_value = "."
    config.getboolean.side_effect = lambda name, default: default
    printer = config.get_printer()
    reactor = printer.get_reactor()
    reactor.monotonic.return_value = 0.
    gcode = printer.lookup_object.return_value
    gcode.error = CommandError
    gcode.cancel_requested = False
    gcode.get_mutex.return_value.test.return_value = False
    sd = module.VirtualSD(config)
    sd.on_error_gcode.render.return_value = "ERROR_HANDLER"
    binary = isinstance(module._FEATURE_RE.pattern, bytes)

    def feature():
        return sd.get_status(0.)["feature"]

    def load(data):
        sd._reset_file()
        stream = io.BytesIO(data.encode())
        stream.name = "feature.gcode"
        sd.current_file = stream if binary else io.TextIOWrapper(stream, newline="")
        sd.file_size = len(data.encode())
        sd.do_resume()

    seen = []

    def dispatch(line):
        if line.startswith("FEATURE_TEST"):
            seen.append((line, feature()))
            if line == "FEATURE_TEST_PAUSE":
                sd.do_pause()
            elif line == "FEATURE_TEST_JUMP":
                sd.set_file_position(jump)
            elif line == "FEATURE_TEST_ERROR":
                raise CommandError("feature test")

    gcode.run_script.side_effect = dispatch
    case.assertEqual(feature(), "")
    # Метка пересекает границу блока чтения; не влияет на положение файла.
    data = ";" + "x" * (32763 if binary else 8187) + "\n"
    data += ("; FEATURE: Sparse infill\r\nFEATURE_TEST_1\n"
             "; обычный комментарий\nFEATURE_TEST_PAUSE\n"
             "FEATURE_TEST_2\n;TYPE:Internal infill\nFEATURE_TEST_3\n"
             "FEATURE_TEST_4 ;TYPE:WALL\n\t;type: FILL  \nFEATURE_TEST_5\n"
             ";structure:infill ; extra\nFEATURE_TEST_6\n"
             ";TYPE:Внешняя стенка\nFEATURE_TEST_7\n"
             ";TYPE_OTHER:ignored\n; FEATURE: \nFEATURE_TEST_8\n")
    load(data)
    sd.work_handler(0.)
    case.assertEqual(feature(), "Sparse infill")
    case.assertEqual(sd.file_position, len(data[:data.index("FEATURE_TEST_2")].encode()))
    sd.do_resume()
    sd.work_handler(0.)
    case.assertEqual(seen, [
        ("FEATURE_TEST_1", "Sparse infill"),
        ("FEATURE_TEST_PAUSE", "Sparse infill"),
        ("FEATURE_TEST_2", "Sparse infill"),
        ("FEATURE_TEST_3", "Internal infill"),
        ("FEATURE_TEST_4 ;TYPE:WALL", "Internal infill"),
        ("FEATURE_TEST_5", "FILL"), ("FEATURE_TEST_6", "infill"),
        ("FEATURE_TEST_7", "Внешняя стенка"), ("FEATURE_TEST_8", ""),
    ])
    case.assertEqual(sd.file_position, len(data.encode()))
    case.assertEqual(feature(), "")

    seen.clear()
    data = (";TYPE:FILL\nFEATURE_TEST_JUMP\n;TYPE:WALL\n"
            "FEATURE_TEST_9\n;TYPE:SKIN\nFEATURE_TEST_PAUSE\n")
    jump = data.index("FEATURE_TEST_9")
    load(data)
    sd.work_handler(0.)
    case.assertEqual(seen, [("FEATURE_TEST_JUMP", "FILL"),
                            ("FEATURE_TEST_9", ""),
                            ("FEATURE_TEST_PAUSE", "SKIN")])
    sd.cmd_M26(Mock(get_int=lambda *args, **kwargs: 0))
    case.assertEqual(feature(), "")
    for operation in (sd.do_cancel, sd._reset_file):
        load(";TYPE:FILL\nFEATURE_TEST_PAUSE\n")
        sd.work_handler(0.)
        case.assertEqual(feature(), "FILL")
        operation()
        case.assertEqual(feature(), "")

    load(";TYPE:FILL\nFEATURE_TEST_ERROR\n")
    sd.work_handler(0.)
    case.assertEqual(seen[-1], ("FEATURE_TEST_ERROR", "FILL"))
    case.assertEqual(feature(), "")
    sd._reset_file()
