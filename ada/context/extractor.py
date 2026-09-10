"""
ADA 0.4 ContextEngine SymbolExtractor.
Parses Python source files using stdlib ast, and JS/TS using high-confidence regex rules.
Degrades gracefully to 0 extracted symbols when parsing fails or is unconfident.
"""

import ast
import re
from pathlib import Path
from typing import List, Optional

from ada.context.models import FileInfo, SymbolInfo, SymbolKind


class SymbolExtractor:
    """
    Extracts structural code symbols (classes, methods, functions, async functions, signatures)
    from source code files.
    """

    EXTRACTOR_VERSION: str = "1.0"

    def extract_symbols(self, file_info: FileInfo) -> List[SymbolInfo]:
        """
        Reads file content safely and extracts symbols.
        Returns empty list on encoding error, missing file, or unconfident syntax.
        """
        if not file_info.path.exists() or not file_info.path.is_file():
            return []

        try:
            content = file_info.path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return []

        if file_info.language == "python":
            return self._extract_python(content)
        elif file_info.language in ("javascript", "typescript"):
            return self._extract_js_ts(content)
        elif file_info.language == "markdown":
            return self._extract_markdown(content)
        else:
            return []

    def _extract_python(self, content: str) -> List[SymbolInfo]:
        symbols: List[SymbolInfo] = []
        try:
            tree = ast.parse(content)
        except Exception:
            return []

        for node in ast.iter_child_nodes(tree):
            if isinstance(node, ast.ClassDef):
                cls_sig = f"class {node.name}"
                doc = ast.get_docstring(node) or ""
                doc_summary = doc.split("\n")[0].strip() if doc else ""
                symbols.append(
                    SymbolInfo(
                        name=node.name,
                        kind=SymbolKind.CLASS,
                        line_number=node.lineno,
                        signature=cls_sig,
                        docstring_summary=doc_summary,
                    )
                )
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        kind = SymbolKind.ASYNC_FUNCTION if isinstance(item, ast.AsyncFunctionDef) else SymbolKind.METHOD
                        sig = self._python_func_signature(item)
                        m_doc = ast.get_docstring(item) or ""
                        m_doc_sum = m_doc.split("\n")[0].strip() if m_doc else ""
                        symbols.append(
                            SymbolInfo(
                                name=item.name,
                                kind=kind,
                                line_number=item.lineno,
                                signature=sig,
                                parent_symbol=node.name,
                                docstring_summary=m_doc_sum,
                            )
                        )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = SymbolKind.ASYNC_FUNCTION if isinstance(node, ast.AsyncFunctionDef) else SymbolKind.FUNCTION
                sig = self._python_func_signature(node)
                doc = ast.get_docstring(node) or ""
                doc_summary = doc.split("\n")[0].strip() if doc else ""
                symbols.append(
                    SymbolInfo(
                        name=node.name,
                        kind=kind,
                        line_number=node.lineno,
                        signature=sig,
                        docstring_summary=doc_summary,
                    )
                )

        return symbols

    @staticmethod
    def _python_func_signature(node: ast.AST) -> str:
        name = getattr(node, "name", "")
        args = getattr(node, "args", None)
        arg_names = []
        if args and hasattr(args, "args"):
            for a in args.args:
                arg_names.append(a.arg)
        prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
        return f"{prefix}{name}({', '.join(arg_names)})"

    def _extract_js_ts(self, content: str) -> List[SymbolInfo]:
        """
        High-confidence JS/TS regex symbol extractor.
        """
        symbols: List[SymbolInfo] = []
        lines = content.splitlines()

        # Class pattern: class ClassName
        re_class = re.compile(r'^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z0-9_$]+)')
        # Function pattern: function funcName(...) / async function funcName(...)
        re_func = re.compile(r'^\s*(?:export\s+)?(?:default\s+)?(async\s+)?function\s+([A-Za-z0-9_$]+)\s*\(([^)]*)\)')
        # Const arrow pattern: const funcName = (...) => / const funcName = async (...) =>
        re_arrow = re.compile(r'^\s*(?:export\s+)?const\s+([A-Za-z0-9_$]+)\s*=\s*(async\s*)?\(([^)]*)\)\s*=>')

        for idx, line in enumerate(lines, start=1):
            line_str = line.strip()

            m_cls = re_class.match(line_str)
            if m_cls:
                c_name = m_cls.group(1)
                symbols.append(
                    SymbolInfo(
                        name=c_name,
                        kind=SymbolKind.CLASS,
                        line_number=idx,
                        signature=f"class {c_name}",
                    )
                )
                continue

            m_fn = re_func.match(line_str)
            if m_fn:
                is_async = bool(m_fn.group(1))
                f_name = m_fn.group(2)
                f_args = m_fn.group(3).strip()
                kind = SymbolKind.ASYNC_FUNCTION if is_async else SymbolKind.FUNCTION
                prefix = "async function " if is_async else "function "
                symbols.append(
                    SymbolInfo(
                        name=f_name,
                        kind=kind,
                        line_number=idx,
                        signature=f"{prefix}{f_name}({f_args})",
                    )
                )
                continue

            m_arr = re_arrow.match(line_str)
            if m_arr:
                f_name = m_arr.group(1)
                is_async = bool(m_arr.group(2))
                f_args = m_arr.group(3).strip()
                kind = SymbolKind.ASYNC_FUNCTION if is_async else SymbolKind.FUNCTION
                prefix = "async " if is_async else ""
                symbols.append(
                    SymbolInfo(
                        name=f_name,
                        kind=kind,
                        line_number=idx,
                        signature=f"const {f_name} = {prefix}({f_args}) =>",
                    )
                )
                continue

        return symbols

    def _extract_markdown(self, content: str) -> List[SymbolInfo]:
        symbols: List[SymbolInfo] = []
        for idx, line in enumerate(content.splitlines(), start=1):
            if line.startswith("#"):
                parts = line.lstrip("#").strip()
                if parts:
                    symbols.append(
                        SymbolInfo(
                            name=parts,
                            kind=SymbolKind.HEADING,
                            line_number=idx,
                            signature=line.strip(),
                        )
                    )
        return symbols
