"""Полный цикл AD5X: реальные макросы, GCodeMove, zmod_color и zmod_ifs."""
import importlib
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, load_module


def check_cycle(case, m, early, no_change_only=False):
    _, _, directory = case.context.config(case.profile, case.lang, case.screen, case.new)
    host, p = m.host, m.printer
    dispatch = host.dispatch
    client = p["gcode_macro _CLIENT_VARIABLE"]
    move = load_module(directory, "extras/gcode_move.py").load_config(host.section(m.config, "printer"))
    host.objects["gcode_move"] = move
    host.objects["save_variables"] = SimpleNamespace(
        allVariables=m.variables, get_status=lambda _: {"variables": m.variables})
    position = [0., 0., 0., 0.]
    events = []
    loaded = True
    active_channel = None
    refuelling = True
    motion_on = switch_on = False
    waits = []
    feed = []
    limits = {"max_velocity": 300., "max_accel": 5000., "square_corner_velocity": 5.}
    p["toolhead"].update(homed_axes="xyz", extruder="extruder", **limits)

    def physical_move(pos, speed):
        events.append(("move", tuple(position[:3]), tuple(pos[:3])))
        position[:] = pos

    host.objects["toolhead"] = SimpleNamespace(
        move=physical_move, get_position=lambda: position[:], get_status=lambda _: p["toolhead"])
    p["extruder"] = {"target": 210., "temperature": 210., "can_extrude": True}
    p["fan_generic fanM106"] = {"speed": .5}
    sensors = {"head_switch_sensor": client["runout_sensor"],
               "ifs_motion_sensor": client["runout_sensor2"]}
    for name in sensors.values():
        p[name] = {"enabled": True, "filament_detected": True}
    adc = SimpleNamespace(get_last_value=lambda: (10., .8 if loaded else .5))

    # Реальный GCodeMove выполняет G1/G90/G91/G92 и сохранение/возврат состояния.
    # Температура, GPIO, связь с IFS и механика остаются границами стенда.
    def hardware(gcmd):
        nonlocal loaded, active_channel, refuelling, motion_on, switch_on
        name = gcmd.get_command()
        args = gcmd.get_command_parameters()
        events.append((name, tuple(position[:3]), dict(args)))
        if name == "M104":
            p["extruder"]["target"] = gcmd.get_float("S")
        elif name == "SET_HEATER_TEMPERATURE":
            case.assertEqual(gcmd.get("HEATER"), "extruder")
            p["extruder"]["target"] = gcmd.get_float("TARGET")
        elif name == "TEMPERATURE_WAIT":
            case.assertEqual(gcmd.get("SENSOR"), "extruder")
            waits.append((p["extruder"]["target"], tuple(position[:3])))
            p["extruder"]["temperature"] = p["extruder"]["target"]
            case.assertLessEqual(gcmd.get_float("MINIMUM"), p["extruder"]["temperature"])
            case.assertGreaterEqual(gcmd.get_float("MAXIMUM"), p["extruder"]["temperature"])
        elif name == "SET_VELOCITY_LIMIT":
            for key, param in (("max_velocity", "VELOCITY"), ("max_accel", "ACCEL"),
                               ("square_corner_velocity", "SQUARE_CORNER_VELOCITY")):
                if param in args:
                    p["toolhead"][key] = gcmd.get_float(param)
        elif name == "SET_FAN_SPEED":
            if gcmd.get("FAN") == "fanM106":
                p["fan_generic fanM106"]["speed"] = gcmd.get_float("SPEED")
        elif name == "_SET_FILAMENT_SENSOR":
            p[sensors[gcmd.get("SENSOR")]]["enabled"] = bool(gcmd.get_int("ENABLE"))
        elif name == "IFS_F11":
            loaded = False
        elif name == "IFS_F10" and gcmd.get_int("CHECK", 0):
            loaded = True
            feed.append(tuple(position[:3]))
        elif name == "SDCARD_SET_CHANNEL":
            active_channel = gcmd.get_int("CHANNEL")
        elif name == "SDCARD_CLEAR_REFUELLING":
            refuelling = False
        elif name == "IFS_MOTION_ON":
            motion_on = True
        elif name == "IFS_SWITCH_ON":
            switch_on = True
        elif name in ("PAUSE", "PAUSE_BASE"):
            raise AssertionError("Неожиданная пауза при смене филамента")

    mod_dir = DEPS / "z_ad5x/.shell" if case.new else directory / "extras"
    package = ModuleType("test_ad5x_cycle")
    package.__path__ = [str(mod_dir), str(directory / "extras")]
    sys.modules[package.__name__] = package
    try:
        color_module = importlib.import_module(package.__name__ + ".zmod_color")
        ifs_module = importlib.import_module(package.__name__ + ".zmod_ifs")
        with tempfile.TemporaryDirectory(dir=case.context.work) as path:
            work = Path(path)
            native, mapping, filament = (work / name for name in
                                         ("Adventurer5M.json", "file.json", "filament.json"))
            mapping.write_text("[1, 2, 3, 4]")
            native_data = {"general": {"printerSerialNumber": "TEST", "lanCode": "TEST"},
                           "FFMInfo": {"channel": 1, "ffmType1": "PLA", "ffmType2": "PLA"}}
            native.write_text(json.dumps(native_data))
            with (patch.object(color_module, "FFCONFIG", str(native)),
                  patch.object(color_module, "FILE_CONFIG", str(mapping)),
                  patch.object(ifs_module, "FFCONFIG", str(native)),
                  patch.object(ifs_module, "FILE_CONFIG", str(mapping)),
                  patch.object(ifs_module, "TYPECONFIG", str(filament))):
                color = color_module.load_config(host.section(m.config, "zmod_color"))
                host.objects["zmod_color"] = color
                ifs = ifs_module.load_config(host.section(m.config, "zmod_ifs"))
                host.objects["zmod_ifs"] = ifs
                color.ifs = ifs.ifs = True
                color.zmod_ifs = ifs
                color.query_adc = ifs.query_adc = SimpleNamespace(
                    adc={"temperature_sensor filamentValue": adc})
                ifs.ifs_data.update_from_string(
                    f"FFS_state: {ifs_module.FFS_STATUS_READY} silk_state: 15 chan: 1 "
                    "ffs_channels_insert: 1 stall_state: 0 channel_count: 4")

                # Реальные Python-команды смены и выбор материала оставлены.
                boundaries = ("RESPOND", "M400", "M104", "SET_HEATER_TEMPERATURE",
                              "TEMPERATURE_WAIT", "SET_VELOCITY_LIMIT", "SET_FAN_SPEED",
                              "_SET_FILAMENT_SENSOR", "G4", "IFS_F10", "IFS_F11",
                              "IFS_F23", "IFS_F24", "IFS_F39", "IFS_F112", "IFS_F18",
                              "SDCARD_SET_CHANNEL", "SDCARD_CLEAR_REFUELLING",
                              "SDCARD_ENABLE_FFM", "IFS_MOTION_ON", "IFS_SWITCH_ON", "PAUSE")
                for name in boundaries:
                    if name in dispatch.ready_gcode_handlers:
                        dispatch.register_command(name, None)
                    dispatch.register_command(name, hardware)
                host.objects["pause_resume"] = SimpleNamespace(
                    send_pause_command=lambda: None, get_status=lambda _: {"is_paused": False})
                # SAVE_GCODE_STATE в Z-Mod переименовывает штатную команду.
                for callback in host.handlers["klippy:connect"]:
                    if getattr(callback.__self__, "alias", None) == "SAVE_GCODE_STATE":
                        callback()
                move._handle_ready()
                dispatch._handle_ready()
                cutter = (20., client["min_y"])
                trash = (client["custom_park_x"], client["custom_park_y"])
                scenarios = [(mode, layer, xy, False, configured)
                             for mode in (0, 1, 2) for layer in (1, 2)
                             for xy in ((100., 100.), (200., 190.))
                             for configured in (210, 220)]
                scenarios += [(mode, 2, (100., 100.), True, 220) for mode in (0, 1, 2)]
                scenarios += [(0, 2, (-1., 100.), False, 220)]
                if no_change_only:
                    scenarios = [(2, 2, (100., 100.), True, 220)]
                for mode, layer, xy, same, configured in scenarios:
                    start = (*xy, 5.)
                    tag = f"mode={mode} layer={layer} xyz={start} same={same} temp={configured} early={early}"
                    native.write_text(json.dumps(native_data))
                    # T0 и T1 различны для VirtualSD, но могут соответствовать одной катушке.
                    mapping.write_text("[1, 1, 3, 4]" if same else "[1, 2, 3, 4]")
                    filament.write_text(json.dumps({
                        "default": ifs_module.DEFAULT_FILAMENT_SETTINGS.copy(),
                        **{name: {"temp": configured if name == "PLA" else value}
                           for name, value in ifs.temp_defaults.items()}}))
                    m.variables.update(use_trash_on_print=mode, always_full_color_change=0)
                    p["print_stats"].update(state="printing", info={"current_layer": layer})
                    p["extruder"].update(target=210., temperature=210.)
                    p["fan_generic fanM106"]["speed"] = .5
                    p["toolhead"].update(limits)
                    for name in sensors.values():
                        p[name]["enabled"] = True
                    loaded, active_channel, refuelling = True, None, True
                    motion_on = switch_on = False
                    events.clear()
                    waits.clear()
                    feed.clear()
                    move.saved_states.clear()
                    move.base_position[:] = [0., 0., 0., 0.]
                    move.homing_position[:] = [0., 0., 0., 0.]
                    position[:] = [*start, 12.]
                    move.reset_last_position()
                    dispatch.run_script("G90\nM82\nM220 S100\nM221 S100\nG1 F2400")
                    before = move.get_status()
                    dispatch.run_script("_A_CHANGE_FILAMENT CHANNEL=1")
                    after = move.get_status()
                    final = tuple(position[:3])
                    # Режим 2 сознательно не возвращает XYZ: продолжение задаёт слайсер.
                    if mode == 2:
                        if same:
                            expected = (*(cutter if early else xy), 10.)
                            if early:
                                print("zmod#895: эксперимент уводит сопло при двух T на одной катушке в режиме 2", flush=True)
                        else:
                            expected = (*trash, 10.)
                    else:
                        expected = start
                    case.require(final == expected, "ifs.no_change_xy" if no_change_only else "ifs.cycle_xyz",
                                 f"{tag}: {final} != {expected}")
                    case.assertEqual(tuple(move.last_position[:3]), final, tag)
                    if mode != 2:
                        case.assertEqual(after["absolute_coordinates"], before["absolute_coordinates"], tag)
                        case.assertEqual(after["absolute_extrude"], before["absolute_extrude"], tag)
                        # В режиме 0 после раннего возврата ещё идут выгрузка/продувка.
                        if layer == 1 or mode == 1 or same:
                            case.require(after["speed"] == before["speed"], "ifs.cycle_gcode",
                                         f"{tag}: скорость G-code не восстановлена")
                            if xy[0] >= client["min_x"]:
                                case.require(after["gcode_position"].e == before["gcode_position"].e,
                                             "ifs.cycle_gcode", f"{tag}: координата E не восстановлена")
                    case.require(all(p["toolhead"][k] == v for k, v in limits.items()) and
                                 host.objects["gcode_macro _RESTORE_MOTION_LIMITS"].variables["saved"] == 0,
                                 "ifs.cycle_limits", f"{tag}: лимиты движения не восстановлены")
                    case.assertEqual(active_channel, 1, tag)
                    case.assertFalse(refuelling, tag)
                    case.assertTrue(motion_on and switch_on and loaded, tag)
                    case.assertTrue(all(p[name]["enabled"] for name in sensors.values()), tag)
                    case.assertEqual(p["fan_generic fanM106"]["speed"], .5, tag)
                    case.assertEqual(p["extruder"]["target"], float(configured) if mode == 2 and not same else 210., tag)
                    case.assertEqual(host.objects["gcode_macro END_CHANGE_FILAMENT"].variables["last_data"],
                                     {"restore_position": 0, "restore_temp": 0, "temp": 0,
                                      "fan_speed": 0, "channel": 99}, tag)
                    case.assertEqual(len(feed), 0 if same else 1, tag)
                    if not same:
                        # Проверяем ожидание именно при выгрузке, не ожидание при загрузке.
                        first_unload = next(i for i, event in enumerate(events) if event[0] == "IFS_F11")
                        unload_waits = [event for event in events[:first_unload]
                                        if event[0] == "TEMPERATURE_WAIT"]
                        case.assertEqual(len(unload_waits), int(configured > 210), tag)
                        if configured > 210:
                            case.assertEqual(waits[0], (float(configured), (*(cutter if early else xy), 10.)), tag)
                        expected_feed = start if mode == 0 and layer > 1 else (*trash, 10.)
                        case.assertEqual(feed[0], expected_feed, tag)
                        if mode == 0 and xy[0] < client["min_x"]:
                            saved = move.saved_states["cut_filament_after_x_move"]["last_position"]
                            case.assertEqual(tuple(saved[:3]), (*(cutter if early else xy), 10.), tag)
                            if early:
                                print("zmod#895: изменена сохранённая промежуточная точка mode=0 за краем стола", flush=True)
                    else:
                        case.assertFalse(any(name in ("IFS_F10", "IFS_F11") for name, *_ in events), tag)
    finally:
        for name in tuple(sys.modules):
            if name == package.__name__ or name.startswith(package.__name__ + "."):
                sys.modules.pop(name, None)
