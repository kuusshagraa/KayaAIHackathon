"""Pin the installed runtime dependency graph without unrelated host libraries."""
from importlib import metadata
from pathlib import Path
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

roots=["streamlit","pydantic","pdfplumber","pypdf","pypdfium2","openpyxl","reportlab","anthropic","google-genai","mcp","python-dotenv"]
seen={}


def visit(name):
    key=canonicalize_name(name)
    if key in seen:return
    dist=metadata.distribution(name)
    seen[key]=dist.version
    for raw in dist.requires or []:
        req=Requirement(raw)
        if req.marker is None or req.marker.evaluate({"extra":""}):visit(req.name)


for root in roots:visit(root)
target=Path(__file__).resolve().parents[1]/"requirements.lock"
target.write_text("# Tested Python 3.12 / Windows runtime dependency graph.\n# For another platform resolve pyproject.toml (this lock includes Windows wheels).\n"+"\n".join(f"{name}=={version}" for name,version in sorted(seen.items()))+"\n",encoding="utf-8")
print(f"Pinned {len(seen)} runtime dependencies in {target.name}")
