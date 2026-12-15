"""Матрица наблюдаемой эквивалентности FULL/FAST (только для проверенных групп)."""
import ast
import hashlib
import importlib.metadata
import inspect
import json
import os
import re
import sys
from pathlib import Path

from jinja2 import Undefined


SCHEMA = 1
# Сложные интеграционные тесты, загрузка всех конфигов и компиляция
# всегда выполняются полностью. Новая группа по умолчанию не сокращается.
REDUCIBLE = frozenset(("start_print", "start_options", "heating", "cancel_print",
                       "mesh", "mesh_chain", "kamp", "chamber"))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def freeze(value):
    # Не превращаем неизвестные объекты в одинаковые строки.
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, dict):
        return ["dict", [[freeze(k), freeze(v)] for k, v in
                         sorted(value.items(), key=lambda item: (type(item[0]).__name__, repr(item[0])))]]
    if isinstance(value, (list, tuple)):
        return [type(value).__name__, [freeze(v) for v in value]]
    if isinstance(value, Undefined):
        return ["undefined", value._undefined_name]
    raise TypeError(type(value).__name__)


def case_id(test):
    return json.dumps([test.profile.name, test.lang, test.screen, test.new,
                       test.scenario, test.save_variables],
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Observation:
    def __init__(self, test):
        self.events = []
        self.hosts = []
        self.usable = True
        self.test = test
        self.test_file = test.runTest.__code__.co_filename
        self.assertions = {}
        self.previous_trace = None

    def add(self, *values):
        try:
            self.events.append(freeze(values))
        except (TypeError, ValueError):
            self.usable = False

    def start(self):
        self.previous_trace = sys.gettrace()
        if self.previous_trace is not None:
            self.usable = False
            return
        for name in ("assertEqual", "assertIn", "assertNotIn", "assertTrue",
                     "assertFalse", "assertIs", "assertLess", "assertAlmostEqual"):
            original = getattr(self.test, name)
            self.assertions[name] = original

            def check(*args, original=original, name=name, **kwargs):
                if sys._getframe(1).f_code.co_filename == self.test_file:
                    self.add("assertion", name, args, kwargs)
                return original(*args, **kwargs)

            setattr(self.test, name, check)
        sys.settrace(self.trace)

    def stop(self):
        if self.previous_trace is None:
            sys.settrace(None)
        for name, original in self.assertions.items():
            setattr(self.test, name, original)

    def trace(self, frame, event, arg):
        if frame.f_code.co_filename in (self.test_file, "<template>"):
            if event == "line":
                self.add("line", frame.f_code.co_name, frame.f_lineno)
            return self.trace
        return None

    def attach(self, m):
        host = m.host
        try:
            self.hosts.append((m, freeze(m.printer)))
        except (TypeError, ValueError):
            self.usable = False
            return
        engine = host.objects["gcode_macro"]
        def response(message):
            module = host.command_error.__module__ + ".CommandError:"
            self.add("response", message.replace(module, "CommandError:"))

        host.dispatch.register_output_handler(response)
        set_variable = host.set_variable

        def record_variable(name, variable, value):
            self.add("set_variable", name, variable, value)
            return set_variable(name, variable, value)

        host.set_variable = record_variable
        for method in ("getattr", "getitem"):
            original = getattr(engine.env, method)

            def read(obj, key, original=original, method=method):
                result = original(obj, key)
                # Значения листьев, а не все неиспользуемые поля _CLIENT_VARIABLE.
                if isinstance(result, (dict, list, tuple)):
                    observed = ("container", type(result).__name__, len(result))
                elif isinstance(result, Undefined) or result is None or type(result) in (str, int, float, bool):
                    observed = result
                else:
                    # Непрозрачные функции/объекты Jinja могут исполняться;
                    # результат, ветви и изменения состояния фиксируются отдельно.
                    observed = ("object", type(result).__name__)
                self.add("read", method, key, observed)
                return result

            setattr(engine.env, method, read)

        for section, macro in host.objects.items():
            if not section.startswith("gcode_macro "):
                continue
            original = macro.template.render
            source = digest(m.config.get(section, "gcode"))

            def render(context=None, original=original, section=section, source=source):
                self.add("macro", section, source)
                try:
                    output = original(context)
                except host.command_error:
                    # Точная причина проверяется expect_command_error.
                    self.add("command_error", section)
                    raise
                self.add("output", output)
                return output

            macro.template.render = render

    def finish(self, test):
        if not self.usable or not self.hosts or not (test.rendered or test.chained):
            return None
        try:
            for m, before in self.hosts:
                # Сравниваем только изменившиеся поля, а не отличающиеся,
                # но не использованные параметры модели/датчика.
                old = dict((json.dumps(k, ensure_ascii=False), v) for k, v in before[1])
                after = freeze(m.printer)
                new = dict((json.dumps(k, ensure_ascii=False), v) for k, v in after[1])
                delta = [(key, old.get(key), new.get(key))
                         for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)]
                self.add("state", delta)
                self.add("trace", m.host.trace)
            if not self.usable:
                return None
            # Языки и разные реализации Klipper пока не объединяем.
            return digest([test.profile.repo, test.lang, test.new, test.scenario,
                           test.save_variables, sorted(test.rendered), sorted(test.chained),
                           self.events])
        except (TypeError, ValueError):
            return None


def tree_key(root, patterns, revision):
    # Хэшируем содержимое реально используемых файлов, а не HEAD целиком:
    # изменение документации вне sparse checkout не сбрасывает матрицу.
    files = set()
    for pattern in patterns:
        for path in root.glob(pattern):
            if path.is_dir() and not path.is_symlink():
                files.update(path.rglob("*"))
            else:
                files.add(path)
    items = []
    for path in sorted(files):
        if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
            continue
        if not path.is_file() and not path.is_symlink():
            continue
        content = revision if path.is_symlink() and path.is_dir() else None
        if path.is_file():
            checksum = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    checksum.update(block)
            content = checksum.hexdigest()
        items.append((str(path.relative_to(root)), content,
                      os.readlink(path) if path.is_symlink() else None))
    return digest(items)


def source_key(base, deps, revisions, generator_version):
    # Общие входы консервативны: любое изменение макросов/конфигов/рантайма
    # аннулирует старое наблюдение, даже если изменённая ветвь не исполнялась.
    paths = sorted([*base.glob("*.cfg"), *base.glob("csv/**/*"),
                    *(p for p in (base / "tests").glob("*.py")
                      if not p.name.endswith("_test.py")),
                    *base.glob(".github/actions/regression-setup/**/*"),
                    *base.glob(".github/workflows/regression*.yml")])
    files = [(str(p.relative_to(base)), hashlib.sha256(p.read_bytes()).hexdigest())
             for p in paths if p.is_file()]
    versions = {name: importlib.metadata.version(name) for name in
                ("Jinja2", "MarkupSafe", "requests", "urllib3", "certifi", "idna", "charset-normalizer", "pyserial")}
    family = (".shell/0.sh", ".shell/.theme", ".shell/.fluidd-theme",
              ".shell/*.py", ".shell/start.sh", ".shell/fix_config.sh",
              ".shell/klipper/*_virtual_sdcard.py", ".shell/patch_c5pro.sh",
              ".shell/klipperDaemon", "KAMP", "shell.cfg", "moonraker.conf",
              "translate/en", "translate/ru")
    stock = ("stock/opt/klipper/klippy", "stock5x/usr/prog/klipper/klippy",
             "stockc5pro/usr/prog/klipper/klippy", "stock/opt/klipper/start.sh",
             "stockc5pro/usr/prog/PROGRAM/software/*/start.sh")
    patterns = {"FF": stock, "zmod": ("Native_firmware/config",),
                "z_ff5m": family, "z_ad5x": family, "z_c5pro": family,
                "zmod_klipper": ("klippy",), "zmod_klipper_c5": ("klippy",)}
    dependencies = {repo: tree_key(deps / repo, patterns[repo], revision)
                    for repo, revision in revisions.items()}
    return digest([SCHEMA, files, dependencies, sys.version, generator_version, versions])


def group_key(common, case):
    # Изменение отдельного теста не аннулирует остальные группы.
    # Учитываем локальные импорты тестов транзитивно.
    root = Path(inspect.getfile(case)).parent
    pending = [Path(inspect.getfile(case))]
    files = {}
    while pending:
        path = pending.pop()
        if path.name in files:
            continue
        source = path.read_bytes()
        files[path.name] = hashlib.sha256(source).hexdigest()
        for node in ast.walk(ast.parse(source)):
            names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                     else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            for name in names:
                dependency = root / (name.split(".")[0] + ".py")
                if dependency.is_file():
                    pending.append(dependency)
    return digest([common, files])


def build_groups(tests, signatures):
    buckets = {}
    for test in tests:
        key = case_id(test)
        signature = signatures.get(key)
        # SKIP/нет наблюдения — отдельный запуск, не EQUIVALENT.
        bucket = ("signature", signature) if signature else ("single", key)
        buckets.setdefault(bucket, []).append(key)
    return [{"representative": members[0], "members": members,
             "signature": signature if kind == "signature" else None}
            for (kind, signature), members in buckets.items()]


def read_matrix(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") == SCHEMA and isinstance(data.get("groups"), dict):
            return data["groups"]
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return {}


def plan(tests, entry, fingerprint):
    # Любая неполнота/ошибка формата => выполняются все сочетания.
    ids = {case_id(test): test for test in tests}
    if len(ids) != len(tests):
        raise ValueError("Повторяющийся идентификатор сценария")
    try:
        if entry["fingerprint"] != fingerprint:
            return tests, {}
        seen, representatives, omitted = set(), [], {}
        for bucket in entry["buckets"]:
            rep, members, signature = (bucket[k] for k in ("representative", "members", "signature"))
            if not isinstance(members, list) or not members or rep != members[0]:
                return tests, {}
            if any(k not in ids or k in seen for k in members) or len(set(members)) != len(members):
                return tests, {}
            if len(members) > 1:
                if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
                    return tests, {}
                # Не объединяем различные сценарии, языки или семейства Klipper.
                reference = ids[rep]
                if any((ids[k].scenario, ids[k].save_variables, ids[k].lang,
                        ids[k].profile.repo, ids[k].new) !=
                       (reference.scenario, reference.save_variables, reference.lang,
                        reference.profile.repo, reference.new) for k in members):
                    return tests, {}
                omitted[rep] = (signature, [ids[k] for k in members[1:]])
            seen.update(members)
            representatives.append(ids[rep])
        if seen == set(ids):
            return representatives, omitted
    except (KeyError, TypeError, AttributeError, ValueError):
        pass
    return tests, {}


def resolve(omitted, signatures):
    verified, remaining = [], []
    for representative, (signature, members) in omitted.items():
        (verified if signatures.get(representative) == signature else remaining).extend(members)
    return verified, remaining


def write_matrix(path, groups, sources=None):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"schema": SCHEMA, "sources": sources or {}, "groups": groups},
                                    ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)
