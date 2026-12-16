"""Последовательный запуск регрессионных тестов Z-Mod."""
import argparse
import ast
import io
import itertools
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from harness import BASE, DEPS, GENERATOR_PYTHON, LANGS, PROFILES, MatrixContext, Macros, klipper_dir
from regression_matrix import (REDUCIBLE, Observation, build_groups, case_id,
                               group_key, plan, read_matrix, resolve, source_key, write_matrix)
from config_test import ConfigTest
from macros_test import MacrosTest
from start_print_test import StartPrintTest
from start_options_test import StartOptionsTest
from mesh_chain_test import MeshChainTest
from heating_test import HeatingTest
from cancel_print_test import CancelPrintTest
from mesh_test import MeshTest
from kamp_test import KampTest
from chamber_test import ChamberTest
from execution_test import ExecutionTest
from excluded_fans_test import ExcludedFansTest
from move_queue_test import MoveQueueTest
from stepper_timing_test import StepperTimingTest
from startup_test import StartupTest
from service_test import ServiceTest
from display_test import DisplayTest
from maintenance_test import MaintenanceTest
from mesh_calibration_test import MeshCalibrationTest
from md5_test import Md5Test
from md5_file_test import Md5FileTest
from print_file_test import PrintFileTest
from movement_test import MovementTest
from motion_state_test import MotionStateTest
from toolchange_state_test import ToolchangeStateTest
from ifs_lifecycle_test import IfsLifecycleTest
from ad5x_specialized_test import Ad5xSpecializedTest
from ad5x_homing_test import Ad5xHomingTest
from c5_specialized_test import C5SpecializedTest
from filament_menu_test import FilamentMenuTest
from tenz_test import TenzTest
from module_registry_test import ModuleRegistryTest
from c5_sd_lifecycle_test import C5SdLifecycleTest
from filament_test import FilamentTest
from restore_test import RestoreTest
from resonance_test import ResonanceTest
from print_entry_test import PrintEntryTest
from historical_test import ContractViolation, HistoricalTest
from module_color_test import ModuleColorTest
from module_afc_test import ModuleAfcTest
from module_sensors_test import ModuleSensorsTest
from localization_test import LANGUAGES, TranslationTest, RussianMessagesTest, RussianColorTest


GROUPS = (
    ("config", ConfigTest),
    ("macros", MacrosTest),
    ("startup", StartupTest),
    ("start_print", StartPrintTest),
    ("start_options", StartOptionsTest),
    ("heating", HeatingTest),
    ("cancel_print", CancelPrintTest),
    ("mesh", MeshTest),
    ("mesh_chain", MeshChainTest),
    ("kamp", KampTest),
    ("chamber", ChamberTest),
    ("execution", ExecutionTest),
    ("excluded_fans", ExcludedFansTest),
    ("move_queue", MoveQueueTest),
    ("stepper_timing", StepperTimingTest),
    ("service", ServiceTest),
    ("display", DisplayTest),
    ("maintenance", MaintenanceTest),
    ("mesh_calibration", MeshCalibrationTest),
    ("md5", Md5Test),
    ("md5_file", Md5FileTest),
    ("print_file", PrintFileTest),
    ("movement", MovementTest),
    ("motion_state", MotionStateTest),
    ("toolchange_state", ToolchangeStateTest),
    ("ifs_lifecycle", IfsLifecycleTest),
    ("ad5x_specialized", Ad5xSpecializedTest),
    ("ad5x_homing", Ad5xHomingTest),
    ("c5_specialized", C5SpecializedTest),
    ("filament_menu", FilamentMenuTest),
    ("tenz", TenzTest),
    ("module_registry", ModuleRegistryTest),
    ("c5_sd_lifecycle", C5SdLifecycleTest),
    ("filament", FilamentTest),
    ("restore", RestoreTest),
    ("resonance", ResonanceTest),
    ("print_entry", PrintEntryTest),
    ("historical", HistoricalTest),
    ("module_color", ModuleColorTest),
    ("module_afc", ModuleAfcTest),
    ("module_sensors", ModuleSensorsTest),
    ("translations", TranslationTest),
    ("russian_messages", RussianMessagesTest),
    ("russian_color", RussianColorTest),
)


class RegressionResult(unittest.TextTestResult):
    observe = False

    def startTest(self, test):
        super().startTest(test)
        self.log_output = io.StringIO()
        self.log_handler = logging.StreamHandler(self.log_output)
        self.log_handler.setLevel(logging.WARNING)
        logging.getLogger().addHandler(self.log_handler)
        if self.observe:
            test.observation = Observation(test)
            test.observation.start()

    def stopTest(self, test):
        if test.observation is not None:
            test.observation.stop()
            test.observation = None
        logging.getLogger().removeHandler(self.log_handler)
        if self.log_output.getvalue():
            self.stream.writeln(self.log_output.getvalue())
        self.log_handler.close()
        super().stopTest(test)

    def addFailure(self, test, err):
        error = err[1]
        if (isinstance(error, ContractViolation) and not self.log_output.getvalue()
                and error.code == getattr(test, "expected_contract", None)):
            self.addExpectedFailure(test, err)
            self.stream.writeln(f"XFAIL {error.code}: {test}: {error}")
            return
        super().addFailure(test, err)

    def addSuccess(self, test):
        # Неожиданные сообщения не должны скрываться за зелёным статусом.
        if self.log_output.getvalue():
            try:
                test.fail("Неожиданные сообщения Klipper:\n" + self.log_output.getvalue())
            except AssertionError:
                self.addFailure(test, sys.exc_info())
            return
        if getattr(test, "expected_contract", None):
            self.addUnexpectedSuccess(test)
            self.stream.writeln(f"XPASS {test.expected_contract}: {test}")
            return
        key = (test.profile.name, test.lang, test.screen, test.new)
        test.context.rendered.setdefault(key, set()).update(test.rendered)
        test.context.chained.setdefault(key, set()).update(test.chained)
        if test.observation is not None:
            self.signatures[case_id(test)] = test.observation.finish(test)
        super().addSuccess(test)


def run_cases(tests, observe):
    class Result(RegressionResult):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.observe = observe
            self.signatures = {}

    return unittest.TextTestRunner(
        stream=sys.stdout, verbosity=2, resultclass=Result).run(unittest.TestSuite(tests))


def group_modes(name, matrix):
    # Перевод не является независимым параметром аппаратного поведения.
    if name == "move_queue":
        # C-планировщик одинаков для экрана, языка и профилей одного исходника.
        unique = {}
        for profile, lang, screen, new in matrix:
            if not screen:
                unique.setdefault(klipper_dir(profile, new), (profile, lang, screen, new))
        return list(unique.values())
    if name == "translations":
        return [(PROFILES[0], lang, False, True) for lang in LANGUAGES]
    if name in ("russian_messages", "russian_color"):
        profiles = ("AD5M-switch", "AD5X", "C5-Pro") if name == "russian_messages" else ("AD5X", "C5-Pro")
        return [(profile, "ru", False, False) for profile in PROFILES if profile.name in profiles]
    return matrix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--full", action="store_true", help="все сочетания, анализ эквивалентности")
    modes.add_argument("--fast", action="store_true", help="проверенная матрица (по умолчанию)")
    parser.add_argument("--write-matrix", action="store_true", help="сохранить результат FULL")
    parser.add_argument("--matrix", type=Path, default=BASE / "tests/coverage_matrix.json")
    parser.add_argument("groups", nargs="*")
    args = parser.parse_args()
    selected = set(args.groups)
    unknown = selected - {name for name, _ in GROUPS}
    if unknown:
        parser.error("Неизвестные группы: " + ", ".join(sorted(unknown)))
    if not LANGS or not set(LANGS) <= {"en", "ru"} or len(set(LANGS)) != len(LANGS):
        parser.error("ZMOD_TEST_LANGS: только en, ru без повторов")
    if args.write_matrix and (not args.full or selected or LANGS != ("en",)):
        parser.error("Запись матрицы разрешена только после полного FULL на EN и всех языковых проверок")
    matrix = list(itertools.product(PROFILES, LANGS, (True, False), (False, True)))
    if not matrix:
        raise RuntimeError("Пустая матрица")
    stored = {} if args.full else read_matrix(args.matrix)
    learned = {}
    rows = []
    failed = False
    with tempfile.TemporaryDirectory(prefix="zmod-regression-") as path:
        context = MatrixContext(Path(path))
        generator_version = subprocess.check_output(
            [GENERATOR_PYTHON, "--version"], text=True).strip()
        common = source_key(BASE, DEPS, context.revisions, generator_version)
        for name, case in GROUPS:
            if selected and name not in selected:
                continue
            print(f"\n=== {name} ===", flush=True)
            tests = [case(context, *mode, scenario, variables)
                     for mode in group_modes(name, matrix) for scenario, variables in case.SCENARIOS]
            fingerprint = group_key(common, case)
            observe = name in REDUCIBLE
            chosen, omitted = plan(tests, stored.get(name, {}), fingerprint) if observe else (tests, {})
            if len({case_id(test) for test in tests}) != len(tests):
                raise ValueError(f"Дубли сценариев: {name}")
            result = run_cases(chosen, observe)
            results = [result]
            verified, remaining = resolve(omitted, result.signatures)
            equivalent = len(verified)
            for test in verified:
                print(f"{test} ... EQUIVALENT", flush=True)
            if remaining:
                print(f"{name}: изменился отпечаток представителя — проверка остальных сочетаний",
                      flush=True)
                results.append(run_cases(remaining, observe))
            # subTest хранит отдельные записи для одного родительского случая.
            error_cases = {id(getattr(test, "test_case", test))
                           for item in results for test, _ in item.errors}
            failed_cases = {id(getattr(test, "test_case", test))
                            for item in results for test, _ in item.failures} - error_cases
            skipped_cases = {id(getattr(test, "test_case", test))
                             for item in results for test, _ in item.skipped}
            skipped_cases -= error_cases | failed_cases
            errors, failures, skipped = map(len, (error_cases, failed_cases, skipped_cases))
            xfail = sum(len(item.expectedFailures) for item in results)
            xpass = sum(len(item.unexpectedSuccesses) for item in results)
            passed = sum(item.testsRun for item in results) - errors - failures - skipped - xfail - xpass
            successful = all(item.wasSuccessful() for item in results)
            status = ("FAIL" if not successful else "PASS" if passed else
                      "XFAIL" if xfail else "SKIP")
            failed |= not successful
            if passed + errors + failures + skipped + equivalent + xfail + xpass != len(tests):
                raise AssertionError(f"Неполный учёт сценариев: {name}")
            rows.append((name, status, passed, failures, errors, skipped, equivalent, xfail, xpass))
            if observe and successful and not omitted and not xfail:
                buckets = build_groups(tests, result.signatures)
                learned[name] = {"fingerprint": fingerprint, "buckets": buckets}
                print(f"{name}: выполнено {len(tests)}, потенциальный FAST {len(buckets)}", flush=True)
        # Классификация каждой реализации, включая смешанные имена.
        coverage = {}
        nonfunctional = {}
        inventory = {}
        for profile, lang, screen, new in matrix:
            key = (profile.name, lang, screen, new)
            _, cfg, directory = context.config(profile, lang, screen, new)
            inventory[key] = context.inventory[key]
            templates = context.compiled_templates[(directory / "extras/gcode_macro.py").read_bytes()]
            macros = Macros(cfg, profile, lang, new, directory, templates)
            for section in cfg.sections():
                if not section.startswith("gcode_macro "):
                    continue
                macro = section.split()[1].upper()
                code = cfg.get(section, "gcode", fallback="")
                # Jinja даже внутри комментария может выполнять выражения.
                empty = not any(line.strip() and not line.lstrip().startswith((";", "#"))
                                for line in code.splitlines())
                empty = empty and not any(token in code for token in ("{", "}"))
                if empty:
                    variables = {name[9:]: ast.literal_eval(value)
                                 for name, value in cfg.items(section)
                                 if name.startswith("variable_")}
                    kind = "Переменные" if variables else "Заглушка"
                    counts = nonfunctional.setdefault((macro, kind), [0, 0, []])
                    counts[0] += 1
                    counts[2].append("/".join(map(str, key)))
                    try:
                        if macros.render(macro):
                            raise AssertionError("непустой результат")
                        if variables and macros.host.objects[section].variables != variables:
                            raise AssertionError("неверные начальные переменные")
                    except Exception as exc:
                        failed = True
                        print(f"{key}: {macro}: {exc}", flush=True)
                    else:
                        counts[1] += 1
                    continue
                counts = coverage.setdefault(macro, [0, 0, 0, 0])
                counts[0] += 1
                rendered = macro in context.rendered.get(key, set())
                chained = macro in context.chained.get(key, set())
                counts[1] += rendered
                counts[2] += chained
                counts[3] += rendered or chained
    print("\n=== Итог регрессионных тестов ===", flush=True)
    table = ["| Группа | Статус | PASS | FAIL | ERROR | SKIP | EQUIVALENT | XFAIL | XPASS |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        table.append("| " + " | ".join(map(str, row)) + " |")
    table.append("| **Всего** | " + ("FAIL" if failed else (
        "PASS" if any(row[2] for row in rows) else "XFAIL" if any(row[7] for row in rows) else "SKIP")) + " | "
                 + " | ".join(str(sum(row[i] for row in rows)) for i in range(2, 9))
                 + " |")
    report = "\n".join(table) + "\n"
    if coverage:
        missing = [name for name, counts in sorted(coverage.items()) if not counts[3]]
        complete = sum(counts[0] == counts[3] for counts in coverage.values())
        partial = len(coverage) - len(missing) - complete
        report += (f"\n## Функциональное покрытие макросов (не критерий PASS)\n\n"
                   f"Сочетаний с загруженным конфигом: {len(inventory)}/{len(matrix)}. "
                   f"Функциональных имён макросов: {len(coverage)}; ни разу не выполнено: {len(missing)}. "
                   f"Во всех применимых сочетаниях: {complete}; частично: {partial}.\n\n"
                   "| Макрос | Определён | Отдельный рендер | В цепочке | Охвачено сочетаний |\n"
                   "|---|---:|---:|---:|---:|\n")
        for name, counts in sorted(coverage.items()):
            report += "| `" + name + "` | " + " | ".join(map(str, counts)) + " |\n"
        report += "\nТолько реально выполненные успешные сценарии. EQUIVALENT не считается покрытием.\n"
    if nonfunctional:
        report += "\n## Заглушки и хранилища переменных\n\n"
        for kind in ("Заглушка", "Переменные"):
            entries = [v for (name, k), v in nonfunctional.items() if k == kind]
            report += (f"{kind}: {len(entries)} имён, "
                       f"{sum(v[1] for v in entries)}/{sum(v[0] for v in entries)} реализаций проверено.\n")
        report += "\n| Макрос | Категория | Проверено | Всего | Конфигурации |\n|---|---|---:|---:|---|\n"
        for (name, kind), (total, passed, keys) in sorted(nonfunctional.items()):
            report += f"| {name} | {kind} | {passed} | {total} | {', '.join(keys)} |\n"
    print(report, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("## Регрессионные тесты Z-Mod\n\n" + report)
    if args.full and not failed:
        reduction = sum(sum(len(bucket["members"]) - 1 for bucket in entry["buckets"])
                        for entry in learned.values())
        print(f"FULL: потенциально исключаемых повторов: {reduction}", flush=True)
        if args.write_matrix:
            write_matrix(args.matrix, learned, context.revisions)
            print(f"Матрица сохранена: {args.matrix}", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
