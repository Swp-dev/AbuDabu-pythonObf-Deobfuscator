import ast
import sys
import os
import re
from pystyle import Colors, Colorate, Center, Write, System

sys.setrecursionlimit(50000)

KTN_BANNER = r"""
██╗  ██╗████████╗███╗   ██╗
██║ ██╔╝╚══██╔══╝████╗  ██║
█████╔╝    ██║   ██╔██╗ ██║
██╔═██╗    ██║   ██║╚██╗██║
██║  ██╗   ██║   ██║ ╚████║
╚═╝  ╚═╝   ╚═╝   ╚═╝  ╚═══╝

[ AbuDabu Deobfuscator ]
github.com/Swp-dev/AbuDabu-pythonObf-Deobfuscator/
"""


def _safe_eval(expr: str):
    _ALLOWED = {
        '__builtins__': {
            'chr': chr,
            'ord': ord,
            'len': len,
            'range': range,
            'str': str,
            'bytes': bytes,
            'int': int,
            'list': list,
            'tuple': tuple,
            'abs': abs,
        }
    }
    try:
        val = eval(expr, _ALLOWED)
        return val, True
    except Exception:
        return None, False


def _is_lambda_call(node: ast.Call) -> bool:
    return isinstance(node.func, ast.Lambda)


def _is_str_join(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == 'join'):
        return False
    val = node.func.value
    return (
        isinstance(val, ast.Call)
        and isinstance(val.func, ast.Name)
        and val.func.id == 'str'
        and not val.args
        and not val.keywords
    )


def _is_bytes_join(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == 'join'):
        return False
    val = node.func.value
    return (
        isinstance(val, ast.Call)
        and isinstance(val.func, ast.Name)
        and val.func.id == 'bytes'
        and len(val.args) == 1
        and isinstance(val.args[0], ast.List)
        and not val.args[0].elts
    )


def _is_int_wrap(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Name)
        and node.func.id == 'int'
        and len(node.args) == 1
    )


def _is_abudabu_call(node: ast.Call) -> bool:
    return (
        _is_lambda_call(node)
        or _is_str_join(node)
        or _is_bytes_join(node)
        or _is_int_wrap(node)
    )


def _is_abudabu_bool_compare(node: ast.Compare) -> bool:
    if len(node.ops) != 1:
        return False
    if not isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
        return False
    def _is_pure(n: ast.AST) -> bool:
        if isinstance(n, ast.Constant):
            return True
        if isinstance(n, (ast.List, ast.Tuple)):
            return all(_is_pure(e) for e in n.elts)
        if isinstance(n, ast.Subscript):
            return _is_pure(n.value) and _is_pure(n.slice)
        if isinstance(n, ast.Lambda):
            return True
        if isinstance(n, ast.Call):
            return _is_abudabu_call(n) or (isinstance(n.func, ast.Lambda))
        return False

    return _is_pure(node.left) and all(_is_pure(c) for c in node.comparators)


def _is_abudabu_co_class(node: ast.ClassDef) -> bool:
    name = node.name
    if not (name.startswith('_0x') or name.startswith('_x')):
        return False
    if node.bases or node.decorator_list or node.keywords:
        return False
    if not node.body:
        return False
    assigns = sum(1 for s in node.body if isinstance(s, ast.Assign))
    return assigns == len(node.body)


def _find_co_class(tree: ast.Module):
    for i, node in enumerate(tree.body):
        if isinstance(node, ast.ClassDef) and _is_abudabu_co_class(node):
            return i, node
    return -1, None


def _extract_constants(class_node: ast.ClassDef) -> dict:
    constants: dict = {}
    for stmt in class_node.body:
        if not isinstance(stmt, ast.Assign):
            continue
        raw = ast.unparse(stmt.value)
        val, ok = _safe_eval(raw)
        if ok:
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = val
    return constants


class _EvalPass(ast.NodeTransformer):
    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        if not _is_abudabu_call(node):
            return node
        val, ok = _safe_eval(ast.unparse(node))
        if ok and isinstance(val, (str, bytes, int, float)):
            return ast.Constant(value=val)
        return node

    def visit_Subscript(self, node: ast.Subscript):
        self.generic_visit(node)
        if not isinstance(node.slice, ast.Constant):
            return node
        if not isinstance(node.value, ast.List):
            return node
        val, ok = _safe_eval(ast.unparse(node))
        if ok and isinstance(val, (int, float, str)):
            return ast.Constant(value=val)
        return node

    def visit_Compare(self, node: ast.Compare):
        self.generic_visit(node)
        if not _is_abudabu_bool_compare(node):
            return node
        val, ok = _safe_eval(ast.unparse(node))
        if ok and isinstance(val, bool):
            return ast.Constant(value=val)
        return node

class _COSubstPass(ast.NodeTransformer):
    def __init__(self, co_name: str, co_consts: dict):
        self.co_name = co_name
        self.co_consts = co_consts

    def visit_Module(self, node: ast.Module):
        self.generic_visit(node)
        node.body = [
            s for s in node.body
            if not (isinstance(s, ast.ClassDef) and s.name == self.co_name)
        ]
        ast.fix_missing_locations(node)
        return node

    def visit_Attribute(self, node: ast.Attribute):
        self.generic_visit(node)
        if (
            isinstance(node.value, ast.Name)
            and node.value.id == self.co_name
            and node.attr in self.co_consts
        ):
            return ast.Constant(value=self.co_consts[node.attr])
        return node

class _CollapseJoins(ast.NodeTransformer):
    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        if not node.args or not isinstance(node.args[0], ast.List):
            return node
        elts = node.args[0].elts
        if _is_str_join(node):
            if all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in elts):
                return ast.Constant(value=''.join(e.value for e in elts))
        elif _is_bytes_join(node):
            if all(isinstance(e, ast.Constant) and isinstance(e.value, bytes) for e in elts):
                return ast.Constant(value=b''.join(e.value for e in elts))
        return node

class _FixBoolIndex(ast.NodeTransformer):
    def visit_Subscript(self, node: ast.Subscript):
        self.generic_visit(node)
        if isinstance(node.slice, ast.Constant) and type(node.slice.value) is bool:
            node.slice = ast.Constant(value=int(node.slice.value))
        return node

class _RestoreFStrings(ast.NodeTransformer):
    def visit_Call(self, node: ast.Call):
        self.generic_visit(node)
        if not _is_str_join(node):
            return node
        if not node.args or not isinstance(node.args[0], ast.List):
            return node
        elts = node.args[0].elts

        if all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in elts):
            return ast.Constant(value=''.join(e.value for e in elts))

        parts = []
        for elt in elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                parts.append(ast.Constant(value=elt.value))
            else:
                inner = elt
                if (
                    isinstance(elt, ast.Call)
                    and isinstance(elt.func, ast.Name)
                    and elt.func.id == 'str'
                    and len(elt.args) == 1
                    and not elt.keywords
                ):
                    inner = elt.args[0]
                parts.append(ast.FormattedValue(
                    value=inner,
                    conversion=-1,
                    format_spec=None
                ))

        if len(parts) == 1 and isinstance(parts[0], ast.FormattedValue):
            return node

        return ast.JoinedStr(values=parts)

class _RenameVars(ast.NodeTransformer):
    _OBF_PAT = re.compile(r'^(_0x|_x)[0-9a-fA-F_]+$')

    def __init__(self):
        self._map: dict[str, str] = {}
        self._var_cnt = 0
        self._arg_cnt = 0

    def _alias(self, name: str, kind: str = 'var') -> str:
        if name not in self._map:
            if kind == 'arg':
                self._arg_cnt += 1
                self._map[name] = f'arg_{self._arg_cnt}'
            else:
                self._var_cnt += 1
                self._map[name] = f'var_{self._var_cnt}'
        return self._map[name]

    def _is_obf(self, name: str) -> bool:
        return bool(self._OBF_PAT.match(name))

    def visit_Name(self, node: ast.Name):
        if self._is_obf(node.id):
            node.id = self._alias(node.id)
        return node

    def visit_arg(self, node: ast.arg):
        if self._is_obf(node.arg):
            node.arg = self._alias(node.arg, 'arg')
        return node


def deobfuscate(source: str) -> str:
    tree = ast.parse(source)

    _, co_class = _find_co_class(tree)
    co_name = co_class.name if co_class else None

    if co_class:
        co_src = ast.unparse(co_class)
        co_tree = ast.parse(co_src)
        for _ in range(3):
            co_tree = _EvalPass().visit(co_tree)
            ast.fix_missing_locations(co_tree)
        co_consts = _extract_constants(co_tree.body[0])
    else:
        co_consts = {}
    for _ in range(3):
        tree = _EvalPass().visit(tree)
        ast.fix_missing_locations(tree)

    if co_name:
        tree = _COSubstPass(co_name, co_consts).visit(tree)
        ast.fix_missing_locations(tree)

    for _ in range(2):
        tree = _EvalPass().visit(tree)
        ast.fix_missing_locations(tree)

    for _ in range(2):
        tree = _CollapseJoins().visit(tree)
        ast.fix_missing_locations(tree)

    tree = _RestoreFStrings().visit(tree)
    ast.fix_missing_locations(tree)

    tree = _FixBoolIndex().visit(tree)
    ast.fix_missing_locations(tree)

    tree = _RenameVars().visit(tree)
    ast.fix_missing_locations(tree)

    return ast.unparse(tree)


def post_process(source: str) -> str:
    source = re.sub(r"str\(\)\.join\(\['((?:[^'\\]|\\.)*)'\]\)", r"'\1'", source)
    source = re.sub(r'str\(\)\.join\(\["((?:[^"\\]|\\.)*)"\]\)', r'"\1"', source)
    return source

def main():
    System.Clear()
    print(Colorate.Diagonal(Colors.cyan_to_blue, Center.XCenter(KTN_BANNER)))
    print()

    Write.Print(
        "  [?] Nhập đường dẫn file obfuscated (.py): ",
        Colors.cyan_to_blue,
        interval=0.01,
    )
    input_file = input().strip().strip('"').strip("'")

    if not input_file:
        Write.Print("\n  [!] Không có file được nhập.\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)

    if not os.path.isfile(input_file):
        Write.Print(f"\n  [!] Không tìm thấy file: {input_file}\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)

    if not input_file.endswith('.py'):
        Write.Print("\n  [!] File phải có đuôi .py\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)

    print()
    Write.Print("  [*] Đang đọc file...\n", Colors.cyan_to_blue, interval=0.01)

    try:
        source = open(input_file, 'r', encoding='utf-8', errors='ignore').read()
    except Exception as e:
        Write.Print(f"\n  [!] Lỗi đọc file: {e}\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)

    Write.Print("  [*] Đang deobfuscate...\n", Colors.cyan_to_blue, interval=0.01)

    try:
        result = deobfuscate(source)
        result = post_process(result)
    except SyntaxError as e:
        Write.Print(f"\n  [!] Lỗi cú pháp khi parse file: {e}\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)
    except RecursionError:
        Write.Print(
            "\n  [!] File khó vl đệ quy quá sâu.\n",
            Colors.red_to_yellow, interval=0.01
        )
        sys.exit(1)
    except Exception as e:
        Write.Print(f"\n  [!] Lỗi: {e}\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)

    output_file = input_file[:-3] + '-deobf.py'

    try:
        open(output_file, 'w', encoding='utf-8', errors='ignore').write(result)
    except Exception as e:
        Write.Print(f"\n  [!] Lỗi ghi file: {e}\n", Colors.red_to_yellow, interval=0.01)
        sys.exit(1)

    Write.Print("  [+] Deobfuscate thành công!\n", Colors.green_to_cyan, interval=0.01)
    Write.Print(f"  [+] File output: {output_file}\n\n", Colors.green_to_cyan, interval=0.01)


if __name__ == '__main__':
    main()
