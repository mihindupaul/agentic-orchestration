"""Example requests kept as files in `examples/agent_requests/` at the top of the repository: demos of what a
person can ask, and test cases. Two forms:

- `NN_name.txt`: a request in a paragraph, plus `#` lines for people that are not sent to the AI. One of them
  says what the agent should do: `# expect: plan` (hand in a spec) or `# expect: no plan` (explain or ask).
- `NN_name.md`: a request written as a structured document (headings, lists, a table of the deck), sent as it
  is. A front matter block between `---` lines at the top holds the notes for people and the `expect:` line.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

FOLDER = (
    Path(__file__).resolve().parents[2] / "examples" / "agent_requests"
)  # <repo>/examples/agent_requests


@dataclass
class Example:
    name: str  # file name without its suffix, e.g. "03_rules_per_vial"
    request: str  # what is sent to the AI
    expect_plan: (
        bool  # True: a spec should come back; False: an explanation or a question
    )
    notes: str  # the other # lines (.txt) or the front matter's other lines (.md)
    markdown: bool = (
        False  # a structured document (.md), shown formatted in the conversation
    )


def parse(name: str, text: str) -> Example:
    """A paragraph request (.txt): `#` lines are notes, the rest is joined into one paragraph."""
    notes, request, expect = [], [], None
    for line in text.splitlines():
        if line.startswith("#"):
            note = line.lstrip("#").strip()
            if note.lower().startswith("expect:"):
                expect = note.split(":", 1)[1].strip().lower()
            else:
                notes.append(note)
        elif line.strip():
            request.append(line.strip())
    if expect not in ("plan", "no plan"):
        raise ValueError(
            f"{name}: needs a line '# expect: plan' or '# expect: no plan'"
        )
    if not request:
        raise ValueError(f"{name}: has no request")
    return Example(name, " ".join(request), expect == "plan", "\n".join(notes))


def parse_markdown(name: str, text: str) -> Example:
    """A document request (.md): the front matter between the first two `---` lines holds `expect:` and the
    notes; everything after it is the request, sent with its formatting."""
    lines = text.strip().splitlines()
    if (
        not lines
        or lines[0].strip() != "---"
        or "---" not in (l.strip() for l in lines[1:])
    ):
        raise ValueError(
            f"{name}: needs a front matter block between '---' lines with 'expect: ...'"
        )
    end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    notes, expect = [], None
    for line in lines[1:end]:
        if line.strip().lower().startswith("expect:"):
            expect = line.split(":", 1)[1].strip().lower()
        else:
            notes.append(line.strip())
    if expect not in ("plan", "no plan"):
        raise ValueError(
            f"{name}: needs a line 'expect: plan' or 'expect: no plan' in its front matter"
        )
    request = "\n".join(lines[end + 1 :]).strip()
    if not request:
        raise ValueError(f"{name}: has no request")
    return Example(
        name, request, expect == "plan", "\n".join(notes).strip(), markdown=True
    )


def load(path: Path) -> Example:
    return (parse_markdown if path.suffix == ".md" else parse)(
        path.stem, path.read_text()
    )


def all_examples(folder: Path = FOLDER) -> list[Example]:
    """Every `NN_name.txt` and `NN_name.md` in the folder, in name order (README.md is not an example)."""
    paths = [
        p
        for p in folder.iterdir()
        if p.suffix in (".txt", ".md") and p.name != "README.md"
    ]
    return [load(p) for p in sorted(paths, key=lambda p: p.name)]


def find(key: str, folder: Path = FOLDER) -> Example:
    """An example by number ("3", "03"), by name or name prefix, or a path to any .txt or .md file."""
    path = Path(key)
    if path.suffix in (".txt", ".md") and path.is_file():
        return load(path)
    matches = [
        e
        for e in all_examples(folder)
        if e.name == key
        or e.name.startswith(key)
        or (key.isdigit() and e.name.split("_")[0] == f"{int(key):02d}")
    ]
    if len(matches) != 1:
        raise LookupError(f"no single example matches {key!r} ({len(matches)} found)")
    return matches[0]
