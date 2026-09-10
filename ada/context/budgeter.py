"""
ADA 0.4 ContextEngine TokenBudgeter.
Formats ranked files and symbols into a concise RepoMap ASCII outline,
guaranteeing total output string never exceeds configured max_tokens limit.
"""

math_ceil = None
import math
from typing import List, Tuple

from ada.context.models import FileInfo, SymbolInfo, SymbolRelationship


class TokenBudgeter:
    """
    Formats ranked RepoMap nodes into text outline and strictly truncates output at max_tokens.
    Token estimation formula: ceil(len(text) / 4.0).
    """

    @staticmethod
    def estimate_tokens(text: str) -> int:
        if not text:
            return 0
        return math.ceil(len(text) / 4.0)

    def format_and_truncate(
        self,
        ranked_files: List[Tuple[FileInfo, float]],
        max_tokens: int = 1024,
    ) -> Tuple[str, List[str], List[SymbolInfo], List[SymbolRelationship], int, bool]:
        """
        Formats RepoMap outline line-by-line while tracking estimated tokens.
        Returns: (repo_map_text, selected_files, selected_symbols, relationships, estimated_tokens, truncated)
        """
        lines: List[str] = ["=== PROJECT REPO MAP ===", ""]
        selected_files: List[str] = []
        selected_symbols: List[SymbolInfo] = []
        relationships: List[SymbolRelationship] = []
        truncated = False

        current_text = "\n".join(lines)
        if self.estimate_tokens(current_text) > max_tokens:
            return "=== PROJECT REPO MAP (TRUNCATED) ===", [], [], [], max_tokens, True

        for file_info, score in ranked_files:
            file_header = f"{file_info.relative_path}"
            temp_lines = lines + [file_header]
            temp_text = "\n".join(temp_lines)

            if self.estimate_tokens(temp_text) > max_tokens:
                truncated = True
                break

            lines.append(file_header)
            selected_files.append(file_info.relative_path)

            # Sort symbols deterministically: line_number asc -> symbol_name asc
            sorted_symbols = sorted(
                file_info.symbols,
                key=lambda s: (s.line_number, s.name),
            )

            for sym in sorted_symbols:
                if sym.parent_symbol:
                    sym_line = f"    def {sym.name}{self._clean_signature(sym.signature)} [L{sym.line_number}]"
                elif sym.kind.value == "class":
                    sym_line = f"  class {sym.name}"
                else:
                    sym_line = f"  def {sym.name}{self._clean_signature(sym.signature)} [L{sym.line_number}]"

                test_lines = lines + [sym_line]
                test_text = "\n".join(test_lines)

                if self.estimate_tokens(test_text) > max_tokens:
                    truncated = True
                    break

                lines.append(sym_line)
                selected_symbols.append(sym)

            lines.append("")  # Blank line separator
            if truncated:
                break

        final_text = "\n".join(lines).strip()
        est_tokens = self.estimate_tokens(final_text)

        return final_text, selected_files, selected_symbols, relationships, est_tokens, truncated

    @staticmethod
    def _clean_signature(signature: str) -> str:
        if not signature:
            return ""
        if "(" in signature and ")" in signature:
            start = signature.find("(")
            end = signature.rfind(")")
            return signature[start : end + 1]
        return ""
