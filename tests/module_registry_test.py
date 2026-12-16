"""Инвентаризация команд модулей, выбранных настоящим конфигом Z-Mod."""
import ast
from functools import lru_cache

from harness import DEPS, MatrixCase


@lru_cache(maxsize=None)
def declared_commands(source):
    # Статический список кандидатов; условная регистрация и динамические
    # имена не являются доказательством доступности команды.
    commands, dynamic = set(), 0
    for node in ast.walk(ast.parse(source.read_text(), filename=str(source))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("register_command", "register_mux_command")
                and node.args):
            continue
        if (node.func.attr == "register_command" and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant) and node.args[1].value is None):
            continue
        name = node.args[0]
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            commands.add(name.value.upper())
        else:
            dynamic += 1
    return frozenset(commands), dynamic


def selected_mod_source(tree, directory, new, name):
    source = DEPS / tree.profile.repo / ".shell" / (name + ".py")
    if not new:
        installed = directory / "extras" / source.name
        if installed.read_bytes() != source.read_bytes():
            raise AssertionError(f"Установленный модуль отличается от Z-Mod: {name}")
        return installed
    return source


class ModuleRegistryTest(MatrixCase):
    def runTest(self):
        tree, cfg, directory = self.context.config(self.profile, self.lang, self.screen, self.new)
        modules = sorted({section.split()[0] for section in cfg.sections()
                          if section == "zmod" or section.startswith("zmod_")})
        self.assertIn("zmod", modules)
        rows = []
        for name in modules:
            path = selected_mod_source(tree, directory, self.new, name)
            self.assertTrue(path.is_file(), str(path))
            commands, dynamic = declared_commands(path)
            if name == "zmod":
                self.assertIn("CHECK_MD5", commands, str(path))
            rows.append(f"{name}: {','.join(sorted(commands)) or '-'}"
                        + (f" (+{dynamic} динамических)" if dynamic else ""))
        print(f"MODULE_REGISTRY {self}: " + "; ".join(rows), flush=True)
