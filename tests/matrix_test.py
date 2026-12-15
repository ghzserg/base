"""Самопроверки отбора FAST, без загрузки конфигураций принтеров."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from regression_matrix import (Observation, build_groups, case_id, digest,
                               plan, read_matrix, resolve, tree_key, write_matrix)


def test_case(name, scenario="default", lang="en", new=False):
    return SimpleNamespace(profile=SimpleNamespace(name=name, repo="z_ff5m"),
                           scenario=scenario, lang=lang, screen=False, new=new,
                           save_variables={"mesh_test": 1})


class MatrixTest(unittest.TestCase):
    def setUp(self):
        self.tests = [test_case("AD5M-switch"), test_case("AD5M-motion"),
                      test_case("AD5M-Pro-switch"), test_case("AD5M-Pro-motion")]
        self.signature = digest(["одинаковый результат"])
        self.signatures = {case_id(test): self.signature for test in self.tests}
        self.entry = {"fingerprint": "current",
                      "buckets": build_groups(self.tests, self.signatures)}

    def test_equivalent(self):
        chosen, omitted = plan(self.tests, self.entry, "current")
        self.assertEqual(chosen, self.tests[:1])
        self.assertEqual(omitted[case_id(chosen[0])],
                         (self.signature, self.tests[1:]))

    def test_representative_mismatch(self):
        chosen, omitted = plan(self.tests, self.entry, "current")
        representative = case_id(chosen[0])
        self.assertEqual(resolve(omitted, {representative: self.signature}),
                         (self.tests[1:], []))
        self.assertEqual(resolve(omitted, {representative: digest(["changed"])}),
                         ([], self.tests[1:]))
        self.assertEqual(resolve(omitted, {}), ([], self.tests[1:]))

    def test_source_content(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            path = root / "macro.cfg"
            path.write_text("G1 X1")
            original = tree_key(root, ("*.cfg",), "first")
            (root / "README.md").write_text("unrelated")
            self.assertEqual(tree_key(root, ("*.cfg",), "second"), original)
            path.write_text("G1 X2")
            self.assertNotEqual(tree_key(root, ("*.cfg",), "first"), original)

    def test_stale(self):
        self.assertEqual(plan(self.tests, self.entry, "changed"), (self.tests, {}))

    def test_missing_and_duplicate(self):
        for members in (self.entry["buckets"][0]["members"][:-1],
                        self.entry["buckets"][0]["members"] + [case_id(self.tests[0])],
                        ["unknown", *self.entry["buckets"][0]["members"]]):
            entry = {"fingerprint": "current", "buckets": [
                {"representative": members[0], "members": members,
                 "signature": self.signature}]}
            self.assertEqual(plan(self.tests, entry, "current"), (self.tests, {}))

    def test_invalid_signature(self):
        self.entry["buckets"][0]["signature"] = "x" * 64
        self.assertEqual(plan(self.tests, self.entry, "current"), (self.tests, {}))

    def test_missing_observation(self):
        self.signatures.pop(case_id(self.tests[-1]))
        self.entry["buckets"] = build_groups(self.tests, self.signatures)
        chosen, omitted = plan(self.tests, self.entry, "current")
        self.assertEqual(chosen, [self.tests[0], self.tests[-1]])
        self.assertEqual(len(omitted[case_id(chosen[0])][1]), 2)

    def test_do_not_mix_scenarios_or_languages(self):
        for test in (test_case("other", scenario="different"),
                     test_case("other", lang="ru"),
                     test_case("other", new=True)):
            tests = [self.tests[0], test]
            signatures = {case_id(item): self.signature for item in tests}
            entry = {"fingerprint": "current", "buckets": build_groups(tests, signatures)}
            self.assertEqual(plan(tests, entry, "current"), (tests, {}))

    def test_read_and_write(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "matrix.json"
            self.assertEqual(read_matrix(path), {})
            path.write_text("{", encoding="utf-8")
            self.assertEqual(read_matrix(path), {})
            path.write_text(json.dumps({"schema": 0, "groups": {"mesh": self.entry}}),
                            encoding="utf-8")
            self.assertEqual(read_matrix(path), {})
            write_matrix(path, {"mesh": self.entry})
            self.assertEqual(read_matrix(path), {"mesh": self.entry})

    def test_distinct_observations(self):
        test = self.tests[0]
        test.runTest = self.test_distinct_observations
        a, b = Observation(test), Observation(test)
        a.add("output", "G1 X1")
        b.add("output", "G1 X2")
        self.assertNotEqual(digest(a.events), digest(b.events))
        a.add("unsupported", object())
        self.assertFalse(a.usable)


if __name__ == "__main__":
    unittest.main(verbosity=2)
