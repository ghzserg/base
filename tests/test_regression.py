"""Последовательный запуск регрессионных тестов Z-Mod."""
import io
import itertools
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

from harness import LANGS, PROFILES, MatrixContext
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


GROUPS = (
    ("config", ConfigTest),
    ("macros", MacrosTest),
    ("start_print", StartPrintTest),
    ("start_options", StartOptionsTest),
    ("heating", HeatingTest),
    ("cancel_print", CancelPrintTest),
    ("mesh", MeshTest),
    ("mesh_chain", MeshChainTest),
    ("kamp", KampTest),
    ("chamber", ChamberTest),
    ("execution", ExecutionTest),
)


class RegressionResult(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test)
        self.log_output = io.StringIO()
        self.log_handler = logging.StreamHandler(self.log_output)
        self.log_handler.setLevel(logging.WARNING)
        logging.getLogger().addHandler(self.log_handler)

    def stopTest(self, test):
        logging.getLogger().removeHandler(self.log_handler)
        if self.log_output.getvalue():
            self.stream.writeln(self.log_output.getvalue())
        self.log_handler.close()
        super().stopTest(test)

    def addSuccess(self, test):
        # Неожиданные сообщения не должны скрываться за зелёным статусом.
        if self.log_output.getvalue():
            try:
                test.fail("Неожиданные сообщения Klipper:\n" + self.log_output.getvalue())
            except AssertionError:
                self.addFailure(test, sys.exc_info())
            return
        key = (test.profile.name, test.lang, test.screen, test.new)
        test.context.rendered.setdefault(key, set()).update(test.rendered)
        test.context.chained.setdefault(key, set()).update(test.chained)
        super().addSuccess(test)


def main():
    selected = set(sys.argv[1:])
    unknown = selected - {name for name, _ in GROUPS}
    if unknown:
        print("Неизвестные группы: " + ", ".join(sorted(unknown)), file=sys.stderr)
        return 2
    matrix = list(itertools.product(PROFILES, LANGS, (True, False), (False, True)))
    if not matrix:
        raise RuntimeError("Пустая матрица")
    rows = []
    failed = False
    with tempfile.TemporaryDirectory(prefix="zmod-regression-") as path:
        context = MatrixContext(Path(path))
        for name, case in GROUPS:
            if selected and name not in selected:
                continue
            print(f"\n=== {name} ===", flush=True)
            suite = unittest.TestSuite(
                case(context, *mode, scenario, variables)
                for mode in matrix for scenario, variables in case.SCENARIOS)
            result = unittest.TextTestRunner(
                stream=sys.stdout, verbosity=2, resultclass=RegressionResult).run(suite)
            errors = len(result.errors)
            failures = len(result.failures)
            skipped = len(result.skipped)
            passed = result.testsRun - errors - failures - skipped
            status = "PASS" if result.wasSuccessful() and passed else (
                "SKIP" if result.wasSuccessful() else "FAIL")
            failed |= not result.wasSuccessful()
            rows.append((name, status, passed, failures, errors, skipped))
        # Учёт по каждому сочетанию, а не только объединение имён макросов.
        coverage = {}
        for key, names in context.inventory.items():
            for macro in names:
                counts = coverage.setdefault(macro, [0, 0, 0, 0])
                counts[0] += 1
                rendered = macro in context.rendered.get(key, set())
                chained = macro in context.chained.get(key, set())
                counts[1] += rendered
                counts[2] += chained
                counts[3] += rendered or chained
    print("\n=== Итог регрессионных тестов ===", flush=True)
    table = ["| Группа | Статус | PASS | FAIL | ERROR | SKIP |",
             "|---|---|---:|---:|---:|---:|"]
    for row in rows:
        table.append("| " + " | ".join(map(str, row)) + " |")
    table.append("| **Всего** | " + ("FAIL" if failed else (
        "PASS" if any(row[2] for row in rows) else "SKIP")) + " | "
                 + " | ".join(str(sum(row[i] for row in rows)) for i in range(2, 6))
                 + " |")
    report = "\n".join(table) + "\n"
    if coverage:
        missing = [name for name, counts in sorted(coverage.items()) if not counts[3]]
        complete = sum(counts[0] == counts[3] for counts in coverage.values())
        partial = len(coverage) - len(missing) - complete
        report += (f"\n## Покрытие макросов (инвентаризация, не критерий PASS)\n\n"
                   f"Сочетаний с загруженным конфигом: {len(context.inventory)}/{len(matrix)}. "
                   f"Имен макросов: {len(coverage)}; ни разу не выполнено: {len(missing)}. "
                   f"Во всех применимых сочетаниях: {complete}; частично: {partial}.\n\n"
                   "| Макрос | Определён | Отдельный рендер | В цепочке | Охвачено сочетаний |\n"
                   "|---|---:|---:|---:|---:|\n")
        for name, counts in sorted(coverage.items()):
            report += "| `" + name + "` | " + " | ".join(map(str, counts)) + " |\n"
        report += "\nТолько успешные сценарии. Числа — количество сочетаний, а не покрытие ветвей.\n"
    print(report, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("## Регрессионные тесты Z-Mod\n\n" + report)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
