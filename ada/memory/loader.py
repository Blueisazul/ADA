from pathlib import Path


def load_project_memory(directory: Path) -> str:
    sections = []
    for name in ("project.md", "context.md", "decisions.md"):
        path = directory / name
        if path.exists():
            sections.append(f"## {name}\n{path.read_text(encoding='utf-8')}")
    return "\n\n".join(sections)
