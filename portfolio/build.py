"""Build a static portfolio site from vault project pages, with their measured numbers.

    .venv\\Scripts\\python.exe portfolio\\build.py [--out DIR]
    python -m http.server --directory .review\\portfolio-site     # look at it locally

Reads portfolio/portfolio.json. Per project page it takes the summary (the
front matter `description`) and the measured numbers: bullets / table rows
under a heading containing a word from `numbers_headings`, or a `measured:` list in the
front matter. A page with no numbers gets the configured placeholder. The
site is written outside git (the repo is public, the vault is not) and is
never published from here: publishing waits for Chuen.
"""
import argparse
from html import escape
import json
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CONFIG = HERE / "portfolio.json"


def vault_root():
    if os.environ.get("DENISSE_VAULT"):
        return Path(os.environ["DENISSE_VAULT"])
    sys.path.insert(0, str(ROOT))
    import settings
    return Path(settings.vault())


def split_front(text):
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    return (m.group(1), text[m.end():]) if m else ("", text)


def front_value(front, key):
    m = re.search(rf"^{re.escape(key)}:[ \t]*(.*)$", front, re.M)
    if not m:
        return ""
    v = m.group(1).strip()
    return v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else v


def front_list(front, key):
    """`key: [a, b]` or a `- item` block under `key:`."""
    m = re.search(rf"^{re.escape(key)}:[ \t]*(.*(?:\n[ \t]+-.*)*)", front, re.M)
    if not m:
        return []
    body = m.group(1)
    inline = re.match(r"\[(.*)\]\s*$", body.strip())
    if inline:
        return [s.strip().strip("\"'") for s in inline.group(1).split(",") if s.strip()]
    return [re.sub(r"^\s*-\s*", "", l).strip() for l in body.splitlines()[1:] if l.strip()]


def clean(line):
    line = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", line)   # wikilinks -> text
    line = re.sub(r"[*_`]{1,3}", "", line)                           # bold / code marks
    return re.sub(r"\s+", " ", line.strip().lstrip("-").strip())


def numbers_from(body, cfg):
    heads = [h.lower() for h in cfg["numbers_headings"]]
    has_number = re.compile(cfg["number_pattern"])
    out, inside = [], False
    for line in body.splitlines():
        h = re.match(r"#{1,6}\s+(.*)", line)
        if h:
            title = re.sub(r"\(.*?\)", "", h.group(1)).strip().lower()
            inside = any(k in title for k in heads)   # "Stage 1 result 1" matches "result"
            continue
        if not inside or not has_number.search(line):
            continue
        s = line.strip()
        if s.startswith("|"):
            if re.fullmatch(r"[|\s:-]+", s):
                continue
            s = " — ".join(c.strip() for c in s.strip("|").split("|") if c.strip())
        elif not s.startswith(("-", "*")):
            continue
        out.append(clean(s))
    return out


def load_project(proj, vault, cfg):
    path = vault / proj["page"]
    result = {"name": proj["name"], "summary": "", "numbers": [], "missing": False}
    if not path.is_file():
        result["missing"] = True
        return result
    try:
        front, body = split_front(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        result["missing"] = True
        return result
    result["summary"] = front_value(front, "description")
    result["numbers"] = front_list(front, cfg["frontmatter_key"]) or numbers_from(body, cfg)
    return result


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


CSS = ("body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;"
       "color:#1d1d1f}h1,h2{line-height:1.2}li{margin:.25rem 0}.placeholder{color:#6b6b70;font-style:italic}"
       "a{color:#0a58ca}")


def page(title, inner):
    return (f"<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
            f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{escape(title)}</title><style>{CSS}</style><body>{inner}</body></html>\n")


def render(projects, cfg):
    files = {}
    ph = escape(cfg["placeholder"]).replace("`", "")
    items = []
    for p in projects:
        s = slug(p["name"])
        if p["numbers"]:
            body = "<ul>" + "".join(f"<li>{escape(n)}</li>" for n in p["numbers"]) + "</ul>"
        else:
            body = f"<p class=\"placeholder\">{ph}</p>"
        summary = f"<p>{escape(p['summary'])}</p>" if p["summary"] else ""
        files[f"{s}.html"] = page(
            f"{p['name']} — {cfg['site_title']}",
            f"<p><a href=\"index.html\">&larr; All projects</a></p><h1>{escape(p['name'])}</h1>"
            f"{summary}<h2>Measured numbers</h2>{body}")
        count = f"{len(p['numbers'])} measured" if p["numbers"] else "no numbers yet"
        items.append(f"<li><a href=\"{s}.html\">{escape(p['name'])}</a> ({count})"
                     f"{' — ' + escape(p['summary']) if p['summary'] else ''}</li>")
    files["index.html"] = page(cfg["site_title"],
                               f"<h1>{escape(cfg['site_title'])}</h1><ul>{''.join(items)}</ul>")
    return files


def build(out, vault=None, cfg=None):
    cfg = cfg or json.loads(CONFIG.read_text(encoding="utf-8"))
    vault = Path(vault) if vault else vault_root()
    projects = [load_project(p, vault, cfg) for p in cfg["projects"]]
    projects = [p for p in projects if not p["missing"]]
    files = render(projects, cfg)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, html in files.items():
        (out / name).write_text(html, encoding="utf-8")
    return projects


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", help="output folder (default: output_dir in portfolio.json)")
    args = ap.parse_args(argv)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    out = Path(args.out) if args.out else ROOT / cfg["output_dir"]
    projects = build(out, cfg=cfg)
    for p in projects:
        print(f"{p['name']}: {len(p['numbers'])} numbers")
    print(f"wrote {len(projects) + 1} pages to {out}")


if __name__ == "__main__":
    main()
