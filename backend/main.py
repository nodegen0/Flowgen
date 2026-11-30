import os
import posixpath
import zipfile
import shutil
import networkx as nx
from tree_sitter import Language, Parser
import tree_sitter_python
import tree_sitter_c
import tree_sitter_cpp
import tree_sitter_javascript


def _load_language(language_module, language_name):
    try:
        return Language(language_module.language(), language_name)
    except TypeError:
        return Language(language_module.language())


def _new_parser(language):
    parser = Parser()
    if hasattr(parser, "language"):
        parser.language = language
    else:
        parser.set_language(language)
    return parser


UPLOAD_DIR = os.getenv(
    "UPLOAD_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads"),
)

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    "target",
    "vendor",
    ".idea",
    ".vscode",
}

# ─────────────────────────────────────────────
# File helpers
# ─────────────────────────────────────────────

MAX_UPLOAD_SIZE = 200 * 1024 * 1024  # 200 MB


def save_file(file):
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    safe_name = os.path.basename(file.filename or "upload.zip")
    filepath = os.path.join(UPLOAD_DIR, safe_name)
    bytes_written = 0
    with open(filepath, "wb") as buffer:
        while chunk := file.file.read(1024 * 1024):
            bytes_written += len(chunk)
            if bytes_written > MAX_UPLOAD_SIZE:
                buffer.close()
                if os.path.exists(filepath):
                    os.remove(filepath)
                raise ValueError("File exceeds maximum allowed limit of 200MB.")
            buffer.write(chunk)
    return filepath


def extract_project(zip_path, extract_dir=None):
    filename_only = os.path.splitext(os.path.basename(zip_path))[0]
    base_dir = extract_dir or UPLOAD_DIR
    extract_path = os.path.abspath(os.path.join(base_dir, filename_only))
    os.makedirs(extract_path, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zip_ref:
        for member in zip_ref.infolist():
            target_path = os.path.abspath(os.path.join(extract_path, member.filename))
            if os.path.commonpath([target_path, extract_path]) != extract_path:
                raise ValueError(f"Unsafe path in zip archive: {member.filename}")
        zip_ref.extractall(extract_path)
    return extract_path


def init_parsers():
    PY_LANG = _load_language(tree_sitter_python, "python")
    C_LANG = _load_language(tree_sitter_c, "c")
    CPP_LANG = _load_language(tree_sitter_cpp, "cpp")
    JS_LANG = _load_language(tree_sitter_javascript, "javascript")

    py_parser = _new_parser(PY_LANG)
    c_parser = _new_parser(C_LANG)
    cpp_parser = _new_parser(CPP_LANG)
    js_parser = _new_parser(JS_LANG)

    return {
        ".py": py_parser,
        ".c": c_parser,
        ".h": c_parser,
        ".cpp": cpp_parser,
        ".hpp": cpp_parser,
        ".js": js_parser,
    }


# ─────────────────────────────────────────────
# C/C++ declarator walker
# ─────────────────────────────────────────────

def _decode(node, code: bytes) -> str:
    return code[node.start_byte:node.end_byte].decode(errors="replace")


def get_c_function_parts(node, code) -> tuple[str | None, str | None]:
    """Extract (scope_class, function_name) from a C/C++ declarator node."""
    if node is None:
        return None, None
    if node.type in ("identifier", "field_identifier", "destructor_name", "operator_name"):
        return None, _decode(node, code)
    if node.type in (
        "function_declarator",
        "pointer_declarator",
        "reference_declarator",
        "abstract_pointer_declarator",
        "parenthesized_declarator",
        "array_declarator",
    ):
        decl = node.child_by_field_name("declarator")
        if decl is None:
            for child in node.children:
                if child.type not in ("(", ")", "*", "&", "[", "]"):
                    decl = child
                    break
        return get_c_function_parts(decl, code)
    if node.type == "qualified_identifier":
        scope_node = node.child_by_field_name("scope")
        name_node = node.child_by_field_name("name")
        scope_name = _decode(scope_node, code) if scope_node else None
        _, fn_name = get_c_function_parts(name_node, code)
        return scope_name, fn_name
    return None, None


def get_c_function_name(node, code):
    """Backward-compatible wrapper returning only the function name."""
    _, fn_name = get_c_function_parts(node, code)
    return fn_name


# ─────────────────────────────────────────────
# Symbol table extraction
# ─────────────────────────────────────────────

def make_function_entry(file, line):
    return {"file": file, "line": line, "calls": [], "variables": []}


def make_class_entry(file, line):
    return {"file": file, "line": line, "methods": {}, "variables": []}


def _extract_python_import_from(node, code: bytes) -> list[str]:
    results = []
    module_node = node.child_by_field_name("module_name")
    if module_node:
        mod_text = _decode(module_node, code).strip()
        if mod_text and mod_text.lstrip("."):
            results.append(mod_text)
            return results
    # Handle relative imports like `from . import utils`
    for child in node.children:
        if child.type == "dotted_name":
            results.append(_decode(child, code))
        elif child.type == "aliased_import":
            name_node = child.child_by_field_name("name")
            if name_node:
                results.append(_decode(name_node, code))
    return results


def extract_defs(
    node,
    code,
    ext,
    filepath,
    parent_class=None,
    scope_stack=None,
    symbol_table=None,
    imports=None,
):
    if symbol_table is None:
        symbol_table = {"functions": {}, "classes": {}, "variables": []}
    if scope_stack is None:
        scope_stack = []
    if imports is None:
        imports = []

    filepath = filepath.replace("\\", "/")

    def current_scope():
        return scope_stack[-1] if scope_stack else None

    def register_callable(name: str, line_num: int, class_override: str | None = None) -> str:
        target_cls = class_override or parent_class
        if target_cls:
            if target_cls not in symbol_table["classes"]:
                symbol_table["classes"][target_cls] = make_class_entry(filepath, line_num)
            symbol_table["classes"][target_cls]["methods"][name] = make_function_entry(filepath, line_num)
            return f"{target_cls}.{name}"
        symbol_table["functions"][name] = make_function_entry(filepath, line_num)
        return name

    def add_call(callee: str):
        scope = current_scope()
        if not scope or not callee:
            return
        if "." in scope:
            cls, method = scope.split(".", 1)
            if cls in symbol_table["classes"] and method in symbol_table["classes"][cls]["methods"]:
                symbol_table["classes"][cls]["methods"][method]["calls"].append(callee)
        elif scope in symbol_table["functions"]:
            symbol_table["functions"][scope]["calls"].append(callee)

    def add_variable(name: str, line_num: int):
        entry = {"name": name, "file": filepath, "line": line_num}
        scope = current_scope()
        if not scope:
            symbol_table["variables"].append(entry)
        elif "." in scope:
            cls, method = scope.split(".", 1)
            if cls in symbol_table["classes"] and method in symbol_table["classes"][cls]["methods"]:
                symbol_table["classes"][cls]["methods"][method].setdefault("variables", []).append(entry)
        elif scope in symbol_table["functions"]:
            symbol_table["functions"][scope].setdefault("variables", []).append(entry)

    line = node.start_point[0] + 1

    if ext == ".py":
        if node.type == "import_statement":
            for child in node.children:
                if child.type == "dotted_name":
                    imports.append(_decode(child, code))
                elif child.type == "aliased_import":
                    name_node = child.child_by_field_name("name")
                    if name_node:
                        imports.append(_decode(name_node, code))
        elif node.type == "import_from_statement":
            imports.extend(_extract_python_import_from(node, code))
        elif node.type == "class_definition":
            name_node = node.child_by_field_name("name")
            if name_node:
                class_name = _decode(name_node, code)
                symbol_table["classes"][class_name] = make_class_entry(filepath, line)
                for child in node.children:
                    extract_defs(child, code, ext, filepath, class_name, scope_stack, symbol_table, imports)
            return symbol_table
        elif node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            if name_node:
                name = _decode(name_node, code)
                qualified = register_callable(name, line)
                scope_stack.append(qualified)
                for child in node.children:
                    extract_defs(child, code, ext, filepath, parent_class, scope_stack, symbol_table, imports)
                scope_stack.pop()
            return symbol_table
        elif node.type in ("call", "call_expression"):
            fn_node = node.child_by_field_name("function")
            if fn_node:
                add_call(_decode(fn_node, code))
        elif node.type == "assignment":
            target = node.child_by_field_name("left")
            if target and target.type == "identifier":
                add_variable(_decode(target, code), line)

    elif ext in (".c", ".h", ".cpp", ".hpp", ".js"):
        if node.type == "import_statement":
            src = node.child_by_field_name("source")
            if src:
                imports.append(_decode(src, code).strip("\"'"))
        elif node.type == "preproc_include":
            for child in node.children:
                if child.type == "string_literal":
                    inc = _decode(child, code).strip('"')
                    if inc:
                        imports.append(inc)
                elif child.type == "system_lib_string":
                    inc = _decode(child, code).strip("<>")
                    if inc:
                        imports.append(inc)
        elif node.type in ("class_specifier", "class_definition", "class_declaration"):
            name_node = node.child_by_field_name("name")
            if name_node:
                class_name = _decode(name_node, code)
                symbol_table["classes"][class_name] = make_class_entry(filepath, line)
                for child in node.children:
                    extract_defs(child, code, ext, filepath, class_name, scope_stack, symbol_table, imports)
            return symbol_table
        elif node.type in ("function_definition", "function_declaration"):
            name_node = node.child_by_field_name("name")
            scope_cls = None
            if name_node:
                name = _decode(name_node, code)
            else:
                scope_cls, name = get_c_function_parts(node.child_by_field_name("declarator"), code)
            if name:
                class_override = scope_cls if (scope_cls and scope_cls in symbol_table["classes"]) else None
                qualified = register_callable(name, line, class_override=class_override)
                scope_stack.append(qualified)
                for child in node.children:
                    extract_defs(child, code, ext, filepath, parent_class, scope_stack, symbol_table, imports)
                scope_stack.pop()
            return symbol_table
        elif node.type == "method_definition":
            name_node = node.child_by_field_name("name")
            if name_node:
                name = _decode(name_node, code)
                qualified = register_callable(name, line)
                scope_stack.append(qualified)
                for child in node.children:
                    extract_defs(child, code, ext, filepath, parent_class, scope_stack, symbol_table, imports)
                scope_stack.pop()
            return symbol_table
        elif node.type in ("call_expression", "call"):
            fn_node = node.child_by_field_name("function")
            if fn_node:
                fn_name = _decode(fn_node, code)
                if ext == ".js" and fn_name == "require":
                    args_node = node.child_by_field_name("arguments")
                    if args_node:
                        for arg in args_node.children:
                            if arg.type == "string":
                                imports.append(_decode(arg, code).strip("\"'`"))
                                break
                add_call(fn_name)
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for child in node.children:
                if child.type == "variable_declarator":
                    id_node = child.child_by_field_name("name")
                    val_node = child.child_by_field_name("value")
                    if id_node and val_node and val_node.type in ("arrow_function", "function_expression", "function"):
                        fn_name = _decode(id_node, code)
                        qualified = register_callable(fn_name, line)
                        scope_stack.append(qualified)
                        for sub in val_node.children:
                            extract_defs(sub, code, ext, filepath, parent_class, scope_stack, symbol_table, imports)
                        scope_stack.pop()
                    elif id_node:
                        add_variable(_decode(id_node, code), line)
            return symbol_table

    for child in node.children:
        extract_defs(child, code, ext, filepath, parent_class, scope_stack, symbol_table, imports)

    return symbol_table


# ═══════════════════════════════════════════════════════
# DEPENDENCY GRAPH
# ═══════════════════════════════════════════════════════

def build_dependency_graph(symbol_table: dict, project_path: str) -> nx.DiGraph:
    """
    File-level import dependency graph.
    Nodes  = relative file paths (only files in the project)
    Edges  = file A imports file B  →  A → B

    External stdlib imports (os, sys, react, etc.) are included as
    separate nodes so the frontend can optionally show or hide them.
    """
    G = nx.DiGraph()
    raw_imports = symbol_table.get("imports", {})
    project_files = {fp.replace("\\", "/") for fp in raw_imports.keys()}

    for raw_filepath, modules in raw_imports.items():
        filepath = raw_filepath.replace("\\", "/")
        G.add_node(
            filepath,
            type="file",
            external=False,
            label=posixpath.basename(filepath),
        )

        for mod in modules:
            matched_file = _resolve_import_to_file(mod, project_files, project_path, current_file=filepath)
            mod_clean = mod.lstrip(".") or mod

            if matched_file:
                if matched_file not in G:
                    G.add_node(
                        matched_file,
                        type="file",
                        external=False,
                        label=posixpath.basename(matched_file),
                    )
                if filepath != matched_file:
                    G.add_edge(filepath, matched_file, kind="internal")
            else:
                ext_id = f"[ext] {mod_clean}"
                if ext_id not in G:
                    G.add_node(ext_id, type="library", external=True, label=mod_clean)
                G.add_edge(filepath, ext_id, kind="external")

    return G


def _resolve_import_to_file(
    module_name: str,
    project_files: set,
    project_path: str,
    current_file: str | None = None,
) -> str | None:
    """
    Map a module or include path (e.g. 'analyzer.main', './runner.js', 'my_header.h')
    to a normalized relative file path in project_files.
    """
    if not module_name:
        return None

    normalized_files = {f.replace("\\", "/") for f in project_files}
    mod_posix = module_name.replace("\\", "/")

    candidates = []

    # 1. Explicit relative path (JS/TS/C/C++: ./foo, ../bar.h, etc.)
    if mod_posix.startswith("./") or mod_posix.startswith("../"):
        base_dir = posixpath.dirname(current_file.replace("\\", "/")) if current_file else ""
        joined = posixpath.normpath(posixpath.join(base_dir, mod_posix))
        candidates.extend([
            joined,
            joined + ".py",
            joined + ".js",
            joined + ".jsx",
            joined + ".ts",
            joined + ".tsx",
            joined + ".c",
            joined + ".h",
            joined + ".cpp",
            joined + ".hpp",
            joined + "/index.js",
            joined + "/__init__.py",
        ])

    # 2. Direct header/file include (e.g. "my_header.h" or "sub/util.h")
    if "/" in mod_posix or "." in mod_posix:
        candidates.append(mod_posix)
        if current_file:
            base_dir = posixpath.dirname(current_file.replace("\\", "/"))
            if base_dir:
                candidates.append(posixpath.normpath(posixpath.join(base_dir, mod_posix)))

    # 3. Dotted Python module name (e.g. "analyzer.main" -> "analyzer/main")
    mod_clean = mod_posix.lstrip(".")
    if mod_clean:
        as_path = mod_clean.replace(".", "/")
        candidates.extend([
            as_path + ".py",
            as_path + ".js",
            as_path + ".jsx",
            as_path + ".ts",
            as_path + ".tsx",
            as_path + "/__init__.py",
            as_path + "/index.js",
            as_path + ".c",
            as_path + ".h",
            as_path + ".cpp",
            as_path + ".hpp",
        ])

    for candidate in candidates:
        for known in normalized_files:
            if known == candidate or known.endswith("/" + candidate):
                return known
    return None


# ═══════════════════════════════════════════════════════
# CONTROL FLOW GRAPH
# ═══════════════════════════════════════════════════════

_CFG_BRANCH_NODES = {
    "if_statement",
    "elif_clause",
    "else_clause",
    "for_statement",
    "for_in_statement",
    "while_statement",
    "do_statement",
    "try_statement",
    "except_clause",
    "except_handler",
    "catch_clause",
    "finally_clause",
    "with_statement",
    "match_statement",
    "case_clause",
    "switch_statement",
    "case_statement",
    "default_statement",
}

_CFG_EXIT_NODES = {
    "return_statement",
    "break_statement",
    "continue_statement",
    "raise_statement",
    "throw_statement",
}

_CFG_BLOCK_CONTAINERS = {"block", "statement_block", "compound_statement"}
_CFG_SKIP_TYPES = {
    "{",
    "}",
    ":",
    ";",
    "comment",
    "parameters",
    "formal_parameters",
    "parameter_list",
    "type_parameters",
    "access_specifier",
    "else",
    "elif",
}


def build_cfg_for_function(func_node, code: bytes, func_name: str) -> nx.DiGraph:
    """
    Build a Control Flow Graph for a single function's AST node.

    Each node in the graph has:
        id           — unique string  e.g. "func_name:if:42:3"
        label        — short human-readable description
        kind         — "entry" | "exit" | "statement" | "branch" | "loop" | "return" | "break" | "continue" | "raise" | "throw"
        line         — source line number
        code_snippet — up to 60 chars of the source text
    """
    G = nx.DiGraph()
    counter = {"n": 0}

    def new_id(kind: str, line: int) -> str:
        counter["n"] += 1
        return f"{func_name}:{kind}:{line}:{counter['n']}"

    def snippet(node) -> str:
        raw = code[node.start_byte:node.end_byte].decode(errors="replace")
        single = " ".join(raw.split())
        return single[:60] + ("…" if len(single) > 60 else "")

    entry_id = new_id("entry", func_node.start_point[0] + 1)
    G.add_node(
        entry_id,
        kind="entry",
        label="ENTRY",
        line=func_node.start_point[0] + 1,
        code_snippet="",
    )

    exit_id = new_id("exit", func_node.end_point[0] + 1)
    G.add_node(
        exit_id,
        kind="exit",
        label="EXIT",
        line=func_node.end_point[0] + 1,
        code_snippet="",
    )

    body_node = func_node.child_by_field_name("body")
    if body_node is None:
        for child in func_node.children:
            if child.type in _CFG_BLOCK_CONTAINERS:
                body_node = child
                break

    if body_node is None:
        G.add_edge(entry_id, exit_id)
        return G

    entries, tails = _walk_cfg_block(body_node, code, G, new_id, snippet, exit_id)

    if entries:
        for eid in entries:
            G.add_edge(entry_id, eid)
    else:
        G.add_edge(entry_id, exit_id)

    for tid in tails:
        if tid != exit_id:
            G.add_edge(tid, exit_id)

    return G


def _walk_cfg_block(
    node,
    code: bytes,
    G: nx.DiGraph,
    new_id,
    snippet,
    exit_id: str,
    loop_head_id: str | None = None,
    break_targets: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """
    Recursively build CFG nodes for a block or single statement.
    Returns (entry_ids, tail_ids).
    """
    if node is None:
        return [], []

    # ── Block container: sequence of statements ──────────────────────────
    if node.type in _CFG_BLOCK_CONTAINERS:
        first_entries: list[str] = []
        prev_tails: list[str] = []

        for child in node.children:
            if child.type in _CFG_SKIP_TYPES:
                continue
            c_entries, c_tails = _walk_cfg_block(
                child, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
            )
            if not c_entries and not c_tails:
                continue
            if not first_entries:
                first_entries = c_entries
            for pid in prev_tails:
                for eid in c_entries:
                    G.add_edge(pid, eid)
            prev_tails = c_tails

        return first_entries, prev_tails

    line = node.start_point[0] + 1

    # ── Return / raise / break / continue / throw ────────────────────────
    if node.type in _CFG_EXIT_NODES:
        nid = new_id(node.type, line)
        kind = node.type.replace("_statement", "")
        lbl = snippet(node) if kind in ("return", "raise", "throw") else kind
        G.add_node(nid, kind=kind, label=lbl, line=line, code_snippet=snippet(node))

        if kind == "continue" and loop_head_id:
            G.add_edge(nid, loop_head_id)
        elif kind == "break" and break_targets is not None:
            break_targets.append(nid)
        else:
            G.add_edge(nid, exit_id)

        return [nid], []

    # ── If / elif / else ─────────────────────────────────────────────────
    if node.type == "if_statement":
        cond_node = node.child_by_field_name("condition")
        cond_text = snippet(cond_node) if cond_node else "condition"
        if_nid = new_id("if", line)
        G.add_node(if_nid, kind="branch", label=f"if {cond_text}", line=line, code_snippet=snippet(node))

        all_tails: list[str] = []

        true_body = node.child_by_field_name("consequence") or node.child_by_field_name("body")
        if true_body:
            t_entries, t_tails = _walk_cfg_block(
                true_body, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
            )
            if t_entries:
                for eid in t_entries:
                    G.add_edge(if_nid, eid)
                all_tails.extend(t_tails)
            else:
                all_tails.append(if_nid)
        else:
            all_tails.append(if_nid)

        branches = [c for c in node.children if c.type in ("elif_clause", "else_clause")]
        if not branches:
            alt = node.child_by_field_name("alternative")
            if alt:
                branches = [alt]

        last_cond_nid = if_nid
        has_else = False

        for br in branches:
            br_line = br.start_point[0] + 1
            if br.type == "elif_clause":
                el_cond = br.child_by_field_name("condition")
                el_text = snippet(el_cond) if el_cond else "condition"
                el_nid = new_id("elif", br_line)
                G.add_node(
                    el_nid,
                    kind="branch",
                    label=f"elif {el_text}",
                    line=br_line,
                    code_snippet=snippet(br),
                )
                G.add_edge(last_cond_nid, el_nid)
                last_cond_nid = el_nid

                el_body = br.child_by_field_name("consequence") or br.child_by_field_name("body")
                if el_body:
                    b_entries, b_tails = _walk_cfg_block(
                        el_body, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
                    )
                    if b_entries:
                        for eid in b_entries:
                            G.add_edge(el_nid, eid)
                        all_tails.extend(b_tails)
                    else:
                        all_tails.append(el_nid)
                else:
                    all_tails.append(el_nid)

            elif br.type == "else_clause":
                has_else = True
                inner_nodes = [c for c in br.children if c.type not in _CFG_SKIP_TYPES]
                if inner_nodes:
                    # Handle `else if (...)` in C/C++/JS or `else: <block>` in Python
                    first_inner = inner_nodes[0]
                    e_entries, e_tails = _walk_cfg_block(
                        first_inner, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
                    )
                    if e_entries:
                        for eid in e_entries:
                            G.add_edge(last_cond_nid, eid)
                        all_tails.extend(e_tails)
                    else:
                        all_tails.append(last_cond_nid)
                else:
                    all_tails.append(last_cond_nid)
            else:
                has_else = True
                e_entries, e_tails = _walk_cfg_block(
                    br, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
                )
                if e_entries:
                    for eid in e_entries:
                        G.add_edge(last_cond_nid, eid)
                    all_tails.extend(e_tails)
                else:
                    all_tails.append(last_cond_nid)

        if not has_else:
            all_tails.append(last_cond_nid)

        return [if_nid], all_tails

    # ── For / while / do-while loop ──────────────────────────────────────
    if node.type in ("for_statement", "for_in_statement", "while_statement", "do_statement"):
        kind = node.type.split("_")[0]
        cond_node = node.child_by_field_name("condition") or node.child_by_field_name("left")
        cond_text = snippet(cond_node) if cond_node else "loop"
        loop_nid = new_id(kind, line)
        G.add_node(loop_nid, kind="loop", label=f"{kind} {cond_text}", line=line, code_snippet=snippet(node))

        loop_breaks: list[str] = []
        loop_body = node.child_by_field_name("body")
        if loop_body:
            b_entries, b_tails = _walk_cfg_block(
                loop_body, code, G, new_id, snippet, exit_id, loop_nid, loop_breaks
            )
            for eid in b_entries:
                G.add_edge(loop_nid, eid)
            for bt in b_tails:
                G.add_edge(bt, loop_nid)

        return [loop_nid], [loop_nid] + loop_breaks

    # ── Try / except / catch / finally ───────────────────────────────────
    if node.type == "try_statement":
        try_nid = new_id("try", line)
        G.add_node(try_nid, kind="branch", label="try", line=line, code_snippet="try block")

        pre_finally_tails: list[str] = []
        try_body = node.child_by_field_name("body")
        if try_body:
            tb_entries, tb_tails = _walk_cfg_block(
                try_body, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
            )
            if tb_entries:
                for eid in tb_entries:
                    G.add_edge(try_nid, eid)
                pre_finally_tails.extend(tb_tails)
            else:
                pre_finally_tails.append(try_nid)
        else:
            pre_finally_tails.append(try_nid)

        finally_clause = None
        for clause in node.children:
            if clause.type in ("except_clause", "except_handler", "catch_clause"):
                cl_line = clause.start_point[0] + 1
                cl_nid = new_id(clause.type, cl_line)
                label = clause.type.replace("_clause", "").replace("_handler", "")
                G.add_node(cl_nid, kind="branch", label=label, line=cl_line, code_snippet=snippet(clause))
                G.add_edge(try_nid, cl_nid)

                cl_body = clause.child_by_field_name("body")
                if not cl_body:
                    for sub in clause.children:
                        if sub.type in _CFG_BLOCK_CONTAINERS:
                            cl_body = sub
                            break
                if cl_body:
                    cb_entries, cb_tails = _walk_cfg_block(
                        cl_body, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
                    )
                    if cb_entries:
                        for eid in cb_entries:
                            G.add_edge(cl_nid, eid)
                        pre_finally_tails.extend(cb_tails)
                    else:
                        pre_finally_tails.append(cl_nid)
                else:
                    pre_finally_tails.append(cl_nid)
            elif clause.type == "finally_clause":
                finally_clause = clause

        if finally_clause:
            fin_line = finally_clause.start_point[0] + 1
            fin_nid = new_id("finally", fin_line)
            G.add_node(fin_nid, kind="branch", label="finally", line=fin_line, code_snippet=snippet(finally_clause))
            for pt in pre_finally_tails or [try_nid]:
                G.add_edge(pt, fin_nid)
            fin_body = finally_clause.child_by_field_name("body")
            if not fin_body:
                for sub in finally_clause.children:
                    if sub.type in _CFG_BLOCK_CONTAINERS:
                        fin_body = sub
                        break
            if fin_body:
                f_entries, f_tails = _walk_cfg_block(
                    fin_body, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
                )
                if f_entries:
                    for eid in f_entries:
                        G.add_edge(fin_nid, eid)
                    return [try_nid], f_tails
            return [try_nid], [fin_nid]

        return [try_nid], pre_finally_tails

    # ── With statement ───────────────────────────────────────────────────
    if node.type == "with_statement":
        with_nid = new_id("with", line)
        G.add_node(with_nid, kind="statement", label="with", line=line, code_snippet=snippet(node))
        w_body = node.child_by_field_name("body")
        if w_body:
            b_entries, b_tails = _walk_cfg_block(
                w_body, code, G, new_id, snippet, exit_id, loop_head_id, break_targets
            )
            if b_entries:
                for eid in b_entries:
                    G.add_edge(with_nid, eid)
                return [with_nid], b_tails
        return [with_nid], [with_nid]

    # ── Regular statement ────────────────────────────────────────────────
    nid = new_id(node.type, line)
    label = snippet(node) or node.type.replace("_statement", "").replace("_", " ")
    G.add_node(nid, kind="statement", label=label, line=line, code_snippet=snippet(node))
    return [nid], [nid]


def build_all_cfgs(symbol_table: dict, project_path: str) -> dict:
    """
    Build a CFG for every function and method in the symbol table.
    Returns a dict:  { "qualified_func_name": graph_to_json(G), ... }
    """
    parsers = init_parsers()
    cfgs = {}

    for root, dirs, files in os.walk(project_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for file in files:
            ext = os.path.splitext(file)[1]
            if ext not in parsers:
                continue

            filepath = os.path.join(root, file)
            rel_path = os.path.relpath(filepath, project_path).replace("\\", "/")
            with open(filepath, "rb") as f:
                code = f.read()

            tree = parsers[ext].parse(code)
            _extract_cfgs_from_tree(tree.root_node, code, ext, rel_path, symbol_table, cfgs)

    return cfgs


def _extract_cfgs_from_tree(
    node,
    code: bytes,
    ext: str,
    filepath: str,
    symbol_table: dict,
    cfgs: dict,
    parent_class: str | None = None,
):
    """Walk the AST, find function/method nodes, and build a CFG for each."""
    if node.type in ("class_specifier", "class_definition", "class_declaration"):
        name_node = node.child_by_field_name("name")
        cls_name = _decode(name_node, code) if name_node else parent_class
        for child in node.children:
            _extract_cfgs_from_tree(child, code, ext, filepath, symbol_table, cfgs, parent_class=cls_name)
        return

    if node.type in ("lexical_declaration", "variable_declaration"):
        for child in node.children:
            if child.type == "variable_declarator":
                id_node = child.child_by_field_name("name")
                val_node = child.child_by_field_name("value")
                if id_node and val_node and val_node.type in ("arrow_function", "function_expression", "function"):
                    fn_name = _decode(id_node, code)
                    qualified = f"{parent_class}.{fn_name}" if parent_class else fn_name
                    in_table = (
                        (parent_class and parent_class in symbol_table["classes"] and fn_name in symbol_table["classes"][parent_class]["methods"])
                        or fn_name in symbol_table["functions"]
                    )
                    if in_table:
                        G = build_cfg_for_function(val_node, code, qualified)
                        cfgs[qualified] = graph_to_json(G)
        return

    func_node_types = {"function_definition", "function_declaration", "method_definition"}
    if node.type in func_node_types:
        name_node = node.child_by_field_name("name")
        scope_cls = None
        if name_node:
            name = _decode(name_node, code)
        else:
            scope_cls, name = get_c_function_parts(node.child_by_field_name("declarator"), code)

        effective_cls = scope_cls if (scope_cls and scope_cls in symbol_table["classes"]) else parent_class
        if name:
            qualified = f"{effective_cls}.{name}" if effective_cls else name
            in_table = (
                (effective_cls and effective_cls in symbol_table["classes"] and name in symbol_table["classes"][effective_cls]["methods"])
                or name in symbol_table["functions"]
            )
            if in_table:
                G = build_cfg_for_function(node, code, qualified)
                cfgs[qualified] = graph_to_json(G)
                return

    for child in node.children:
        _extract_cfgs_from_tree(child, code, ext, filepath, symbol_table, cfgs, parent_class=parent_class)


# ═══════════════════════════════════════════════════════
# Graph builders (with smart callee resolution & external filter)
# ═══════════════════════════════════════════════════════

STDLIB_PREFIXES = {
    "os", "sys", "re", "json", "math", "time", "datetime", "pathlib",
    "collections", "itertools", "functools", "typing", "logging",
    "subprocess", "threading", "asyncio", "unittest", "io", "abc",
    "printf", "scanf", "malloc", "free", "memcpy", "strlen",
    "console", "Math", "JSON", "Promise", "Array", "Object",
}


def resolve_callee(caller: str, callee: str, symbol_table: dict) -> str | None:
    """
    Resolve a raw callee string (e.g. 'self.helper', 'this.internal', 'c.compute', 'boot')
    into a canonical node ID present in the call graph, or None if external/unknown.
    """
    if not callee:
        return None

    functions = symbol_table.get("functions", {})
    classes = symbol_table.get("classes", {})

    # Direct top-level function or class constructor call
    if callee in functions or callee in classes:
        return callee

    # Dotted call: Class.method, self.method, this.method, obj.method
    if "." in callee:
        prefix, method_name = callee.rsplit(".", 1)
        if prefix in classes and method_name in classes[prefix].get("methods", {}):
            return f"{prefix}.{method_name}"

        if prefix in ("self", "this", "cls") and "." in caller:
            caller_cls = caller.split(".", 1)[0]
            if caller_cls in classes and method_name in classes[caller_cls].get("methods", {}):
                return f"{caller_cls}.{method_name}"

        # Instance method call like c.compute() or e.init()
        if "." in caller:
            caller_cls = caller.split(".", 1)[0]
            if caller_cls in classes and method_name in classes[caller_cls].get("methods", {}):
                return f"{caller_cls}.{method_name}"

        matching_classes = [
            cls_name
            for cls_name, cls_info in classes.items()
            if method_name in cls_info.get("methods", {})
        ]
        if len(matching_classes) == 1:
            return f"{matching_classes[0]}.{method_name}"
        return None

    # Bare method call inside a class (e.g. C++ boot() called inside Engine.init)
    if "." in caller:
        caller_cls = caller.split(".", 1)[0]
        if caller_cls in classes and callee in classes[caller_cls].get("methods", {}):
            return f"{caller_cls}.{callee}"

    return None


def is_user_defined(name, symbol_table):
    base = name.split(".")[0]
    if name in symbol_table["functions"] or name in symbol_table["classes"]:
        return True
    if "." in name:
        cls_name, method_name = name.split(".", 1)
        if cls_name in symbol_table["classes"] and method_name in symbol_table["classes"][cls_name]["methods"]:
            return True
    return base in symbol_table["classes"] or any(
        name in cls["methods"] for cls in symbol_table["classes"].values()
    )


def build_call_graph(symbol_table, filter_external=True):
    G = nx.DiGraph()
    for func, info in symbol_table["functions"].items():
        G.add_node(func, type="function", file=info.get("file", ""), line=info.get("line", 0))
    for cls, cls_info in symbol_table["classes"].items():
        G.add_node(cls, type="class", file=cls_info.get("file", ""), line=cls_info.get("line", 0))
        for method, m_info in cls_info["methods"].items():
            G.add_node(
                f"{cls}.{method}",
                type="method",
                file=m_info.get("file", ""),
                line=m_info.get("line", 0),
            )

    def add_edges(caller, calls):
        for callee in calls:
            if filter_external:
                if callee.split(".")[0] in STDLIB_PREFIXES:
                    continue
                resolved = resolve_callee(caller, callee, symbol_table)
                if not resolved:
                    continue
                G.add_edge(caller, resolved)
            else:
                resolved = resolve_callee(caller, callee, symbol_table) or callee
                G.add_edge(caller, resolved)

    for func, info in symbol_table["functions"].items():
        add_edges(func, info["calls"])
    for cls, cls_info in symbol_table["classes"].items():
        for method, m_info in cls_info["methods"].items():
            add_edges(f"{cls}.{method}", m_info["calls"])
    return G


def graph_to_json(G: nx.DiGraph) -> dict:
    nodes = [{"data": {"id": n, **G.nodes[n]}} for n in G.nodes]
    edges = [{"data": {"source": u, "target": v, **G.edges[u, v]}} for u, v in G.edges]
    return {"nodes": nodes, "edges": edges}


def analyze_project(project_path: str):
    parsers = init_parsers()
    symbol_table = {"functions": {}, "classes": {}, "variables": []}
    all_imports = {}

    for root, dirs, files in os.walk(project_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for file in files:
            ext = os.path.splitext(file)[1]
            if ext not in parsers:
                continue
            filepath = os.path.join(root, file)
            rel_path = os.path.relpath(filepath, project_path).replace("\\", "/")
            with open(filepath, "rb") as f:
                code = f.read()
            tree = parsers[ext].parse(code)
            file_imports = []
            extract_defs(
                tree.root_node,
                code,
                ext,
                filepath=rel_path,
                symbol_table=symbol_table,
                imports=file_imports,
            )
            all_imports[rel_path] = file_imports

    symbol_table["imports"] = all_imports
    return symbol_table
