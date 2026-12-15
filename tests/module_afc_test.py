"""Регрессии реального AFC на границе zmod_color и print_stats."""
import importlib
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from harness import DEPS, KlipperHost, MatrixCase
from historical_test import ContractViolation, Mutation, mutate_source
from printer_boot import PrinterClock


AFC_MUTATIONS = (
    Mutation("afc_overwrite_map_on_ready", "контракт восстановления AFC", "afc",
             "AD5X", False, "zmod_afc.py",
             "if not os.path.exists(FILE_CONFIG):", "if True:", "afc.restart"),
    Mutation("afc_reset_default", "контракт сохранения карты AFC", "afc",
             "AD5X", False, "zmod_afc.py",
             "allVariables.get('afc_reset', 0)", "allVariables.get('afc_reset', 1)",
             "afc.keep"),
    Mutation("afc_reset_disabled", "контракт сброса карты AFC", "afc",
             "AD5X", False, "zmod_afc.py",
             "allVariables.get('afc_reset', 0) == 1",
             "allVariables.get('afc_reset', 0) == 2", "afc.reset"),
    Mutation("afc_reset_on_error", "контракт восстановления после ошибки", "afc",
             "C5-Pro", False, "zmod_afc.py",
             "state in ('complete', 'cancelled')",
             "state in ('complete', 'cancelled', 'error')", "afc.error"),
    Mutation("afc_pause_loses_printing", "контракт отмены после паузы", "afc",
             "AD5X", False, "zmod_afc.py",
             "printing = state in ('printing', 'paused')",
             "printing = state == 'printing'", "afc.reset"),
    Mutation("afc_map_not_persisted", "контракт SET_MAP", "afc",
             "C5-Pro", False, "zmod_afc.py",
             "atomic_write(FILE_CONFIG, json.dumps(m, indent=2))",
             "pass", "afc.set_map"),
)


class ModuleAfcTest(MatrixCase):
    def runTest(self):
        if self.profile.repo == "z_ff5m":
            self.skipTest("У AD5M нет AFC")
        _, cfg, _ = self.context.config(self.profile, self.lang, self.screen, self.new)
        if not cfg.has_section("zmod_afc"):
            self.skipTest("AFC не включён в конфиг этого режима")
        self.run_contract("afc")

    def run_contract(self, check, mutation=None):
        _, cfg, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        self.assertTrue(cfg.has_section("zmod_afc"))
        source_dir = DEPS / self.profile.repo / ".shell"
        mod_dir = source_dir if self.new else directory / "extras"
        source = mod_dir / "zmod_afc.py"
        self.assertEqual(source.read_bytes(), (source_dir / source.name).read_bytes())
        package = ModuleType("test_afc_extras")
        package.__path__ = [str(mod_dir)]
        with tempfile.TemporaryDirectory(dir=self.context.work) as path:
            work = Path(path)
            if mutation:
                (work / source.name).write_text(mutate_source(source.read_text(), mutation))
                package.__path__.insert(0, str(work))
            sys.modules[package.__name__] = package
            try:
                module = importlib.import_module(package.__name__ + ".zmod_afc")
                with patch.object(module, "FILE_CONFIG", str(work / "file.json")):
                    self.check_mapping(module, cfg, directory, work / "file.json")
            finally:
                for name in tuple(sys.modules):
                    if name == package.__name__ or name.startswith(package.__name__ + "."):
                        sys.modules.pop(name, None)

    def check_mapping(self, module, cfg, directory, mapping):
        default = [1, 2, 3, 4]
        assigned = [3, 2, 1, 4]
        variables = {"afc": 1}
        stats = {"state": "standby"}
        slots = [{"ID": str(i), "HEX": "FFFFFF", "Material": "PLA",
                  "hasFilament": True} for i in default]

        def boot():
            host = KlipperHost(directory)
            clock = PrinterClock()
            clock.bind(host.reactor)
            host.objects["save_variables"] = SimpleNamespace(allVariables=variables)
            host.objects["print_stats"] = SimpleNamespace(get_status=lambda _: stats)
            host.objects["webhooks"] = SimpleNamespace()
            # Статусы внешних модулей — входы; AFC и запись JSON настоящие.
            host.objects["zmod_color"] = SimpleNamespace(
                color_limit=4, lang=self.lang, display=self.screen,
                get_status=lambda _: {"slots": slots, "valid_types": ["PLA", "?"],
                                      "active_tool_id": -1})
            afc = module.load_config(host.section(cfg, "zmod_afc"))
            host.objects["zmod_afc"] = afc
            host.send_event("klippy:ready")
            return host, clock

        def require_map(host, clock, expected, code):
            clock.advance(clock.now + 2.)
            host.objects["AFC"].get_status(clock.now)
            actual = json.loads(mapping.read_text())
            if actual != expected:
                raise ContractViolation(code, f"Карта на диске: {actual}, ожидалось {expected}")
            for i in default:
                lane = host.objects[f"AFC_lane lane{i}"].get_status(clock.now)
                tools = [f"T{t}" for t, slot in enumerate(expected) if slot == i]
                if lane["map"] != tools:
                    raise ContractViolation(code, f"lane{i}: {lane['map']} вместо {tools}")

        host, clock = boot()
        require_map(host, clock, default, "afc.create")
        for cmd in ("SET_MAP", "SET_COLOR", "SET_MATERIAL", "SET_WEIGHT", "CHANGE_TOOL",
                    "TOOL_UNLOAD", "LANE_UNLOAD", "AFC_RESET", "RESET_FAILURE",
                    "AFC_CLEAR_MESSAGE", "SET_SPOOL_ID"):
            self.assertIn(cmd, host.dispatch.ready_gcode_handlers)
        host.dispatch.run_script("SET_MAP LANE=lane3 MAP=T0")
        host.dispatch.run_script("SET_MAP LANE=lane1 MAP=T2")
        require_map(host, clock, assigned, "afc.set_map")
        host, clock = boot()
        require_map(host, clock, assigned, "afc.restart")

        for reset in (None, 0, 1):
            if reset is None:
                variables.pop("afc_reset", None)
            else:
                variables["afc_reset"] = reset
            for terminal in ("complete", "cancelled", "error"):
                stats["state"] = "standby"
                module.atomic_write(str(mapping), json.dumps(assigned))
                host, clock = boot()
                require_map(host, clock, assigned, "afc.restart")
                for state in ("printing", "paused"):
                    stats["state"] = state
                    require_map(host, clock, assigned, "afc.in_print")
                stats["state"] = terminal
                expected = default if reset == 1 and terminal != "error" else assigned
                code = ("afc.error" if terminal == "error" else
                        "afc.reset" if reset == 1 else "afc.keep")
                require_map(host, clock, expected, code)
