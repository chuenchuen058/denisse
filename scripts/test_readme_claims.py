"""README claims stay true: links resolve and the results table matches its JSON.

README.md is what a stranger reads first, so it must not drift from the repo.

  * every relative link (Markdown `[..](..)` and HTML `src=`/`href=`) points
    at a file or folder that exists in this checkout;
  * the "Measured results" section cites one file in demo/results/, that file
    is the latest one there, and every number in its table equals the value
    at the field named in the table header for that row's eval.

Table convention (README "Measured results"): the first column names the
eval in backticks, e.g. `dialogue` or `learning.learning_on`, which resolves
to parts.dialogue.summary or parts.learning.summary.learning_on. Every other
header names its field(s) in backticks, e.g. (`passes` / `attempts`), and
the cell holds that many numbers in the same order.

Other claims are compared with the code or config they describe, by value
(not prose): Orchestra's tick interval, lanes, restart interval and the hub's
restart window; the tray assistant's model and context size; the capture
threshold, theme count and Python version; and every command and path in the
README's code blocks.

    .venv\\Scripts\\python.exe -m unittest discover -s scripts -p "test_readme_claims.py" -v
"""
import json
from pathlib import Path
import re
import unittest
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
RESULTS = ROOT / "demo" / "results"

FENCE = re.compile(r"^```.*?^```", re.M | re.S)
MD_LINK = re.compile(r"(?<!\\)\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_LINK = re.compile(r"""\b(?:src|href)\s*=\s*["']([^"']+)["']""", re.I)
TICKED = re.compile(r"`([^`]+)`")
NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _text() -> str:
    return README.read_text(encoding="utf-8")


def relative_links(text: str) -> list[str]:
    body = FENCE.sub("", text)
    targets = MD_LINK.findall(body) + HTML_LINK.findall(body)
    out = []
    for target in targets:
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith(("#", "//")):
            continue  # http(s), mailto, in-page anchors
        out.append(target)
    return out


def section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not match:
        raise AssertionError(f"README has no '## {heading}' section")
    return match.group(1)


def table_rows(block: str) -> list[list[str]]:
    rows = []
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-+:?", c) for c in cells):
            continue  # the |---| separator
        rows.append(cells)
    return rows


def lookup(data, dotted: str):
    for key in dotted.split("."):
        if not isinstance(data, dict) or key not in data:
            raise KeyError(dotted)
        data = data[key]
    return data


class ReadmeLinks(unittest.TestCase):
    def test_relative_links_resolve(self):
        links = relative_links(_text())
        self.assertGreater(len(links), 5, "expected README to link its evidence")
        missing = []
        for link in links:
            path = unquote(link.split("#", 1)[0].split("?", 1)[0])
            if not path:
                continue
            if not (ROOT / path).resolve().exists():
                missing.append(link)
        self.assertEqual(missing, [], f"README links that do not resolve: {missing}")

    def test_link_parser_sees_both_kinds(self):
        sample = '[a](docs/x.md) <img src="assets/y.svg"/> [b](https://e.com) [c](#top)\n```\n[d](no.md)\n```'
        self.assertEqual(sorted(relative_links(sample)), ["assets/y.svg", "docs/x.md"])

    def test_ci_badge_present(self):
        self.assertIn("actions/workflows/checks.yml/badge.svg", _text())
        self.assertTrue((ROOT / ".github" / "workflows" / "checks.yml").exists())


class ReadmeResults(unittest.TestCase):
    def setUp(self):
        self.block = section(_text(), "Measured results")
        cited = sorted(set(re.findall(r"\]\((demo/results/[^)#\s]+\.json)\)", self.block)))
        self.assertEqual(len(cited), 1, f"Measured results must cite exactly one results file, found {cited}")
        self.cited = ROOT / cited[0]
        self.data = json.loads(self.cited.read_text(encoding="utf-8"))

    def test_cites_latest_results(self):
        latest = sorted(RESULTS.glob("*.json"))[-1]
        self.assertEqual(self.cited.name, latest.name,
                         f"README cites {self.cited.name} but the latest results file is {latest.name}")

    def test_table_numbers_equal_cited_json(self):
        rows = table_rows(self.block)
        self.assertGreaterEqual(len(rows), 2, "Measured results has no table")
        header, body = rows[0], rows[1:]
        fields = [TICKED.findall(h) for h in header]
        self.assertTrue(all(fields[1:]), f"every results column must name its field(s): {header}")
        checked = 0
        for row in body:
            self.assertEqual(len(row), len(header), row)
            names = TICKED.findall(row[0])
            self.assertEqual(len(names), 1, f"first cell must name one eval in backticks: {row[0]}")
            part, _, sub = names[0].partition(".")
            base = f"parts.{part}.summary" + (f".{sub}" if sub else "")
            for cell, keys in zip(row[1:], fields[1:]):
                numbers = NUMBER.findall(cell)
                self.assertEqual(len(numbers), len(keys),
                                 f"{names[0]}: cell {cell!r} should hold {len(keys)} number(s) for {keys}")
                for shown, key in zip(numbers, keys):
                    path = f"{base}.{key}"
                    actual = lookup(self.data, path)
                    self.assertIsInstance(actual, (int, float), path)
                    self.assertEqual(float(shown), float(actual),
                                     f"README shows {shown} for {path}; {self.cited.name} has {actual}")
                    self.assertEqual(shown, str(actual),
                                     f"README shows {shown!r} for {path}; write it as {actual!r}")
                    checked += 1
        self.assertGreater(checked, 0)

    def test_cited_parts_ran(self):
        for row in table_rows(self.block)[1:]:
            part = TICKED.findall(row[0])[0].split(".")[0]
            self.assertEqual(self.data["parts"][part]["status"], "ran", part)


def _json(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
         "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}


def number(token: str) -> int:
    """'40,000' -> 40000, 'ten' -> 10."""
    token = token.lower().replace(",", "")
    return int(token) if token.isdigit() else WORDS[token]


def claim(pattern: str, text: str) -> re.Match:
    """The one place the README states a value; fail loudly if it was reworded away."""
    found = re.search(pattern, text, re.I | re.S)
    if not found:
        raise AssertionError(f"README no longer states a claim matching /{pattern}/; update this test with it")
    return found


class ReadmeOrchestraClaims(unittest.TestCase):
    def test_tick_interval_matches_scheduler(self):
        stated = number(claim(r"Task Scheduler\s+every\s+(\w+)\s+minutes", _text()).group(1))
        ps1 = (ROOT / "orchestra" / "install_task.ps1").read_text(encoding="utf-8")
        actual = int(re.search(r"-RepetitionInterval\s+\(New-TimeSpan\s+-Minutes\s+(\d+)\)", ps1).group(1))
        self.assertEqual(stated, actual, "README tick interval vs orchestra/install_task.ps1")

    def test_named_agents_are_lanes(self):
        lanes = _json("orchestra/config.json")["lane_argv"]
        sentence = claim(r"hands tasks to ([^.]+?),?\s+has a different agent", _text()).group(1)
        names = re.findall(r"[A-Za-z]+", re.sub(r"Claude\s+Code(?![a-z])", "Claude", sentence))
        names = [n.lower() for n in names if n.lower() != "and"]
        self.assertGreaterEqual(len(names), 4, names)
        self.assertEqual([n for n in names if n not in lanes], [], "README names agents that are not lanes")

    def test_hub_restart_claims_match_config(self):
        text = _text()
        every = number(claim(r"at most once every (\w+) minutes", text).group(1)) * 60
        self.assertEqual(every, _json("orchestra/config.json")["atrium_live_restart_every_s"])
        relaunch = _json("atrium/config_defaults.json")["live"]["upkeep"]["relaunch"]
        window = number(claim(r"at most a few restarts per (half hour)", text).group(1).replace("half hour", "thirty")) * 60
        self.assertEqual(window, relaunch["window_s"])
        self.assertGreaterEqual(relaunch["max"], 2, "'a few' restarts")

    def test_named_config_keys_exist(self):
        text = _text()
        orchestra = _json("orchestra/config.json")
        self.assertTrue([k for k in orchestra if k.startswith("atrium_live_restart")])
        self.assertIn("atrium_live_restart*", text)
        live = _json("atrium/config_defaults.json")["live"]
        self.assertIn("upkeep", live)
        self.assertIn("probe", live)
        board = _json("atrium/config.json")["live"]["board"]
        self.assertIn("theme", board)
        self.assertIn("`live.board.theme`", text)
        self.assertIn("`live.board.look`", text)

    def test_upkeep_config_is_where_readme_says(self):
        located = claim(r"Intervals and limits are in `([^`]+)`\s+under", _text()).group(1)
        self.assertIn("upkeep", _json(located)["live"], f"README points at {located} for live -> upkeep")


class ReadmeAtriumClaims(unittest.TestCase):
    def test_capture_threshold(self):
        stated = number(claim(r"every (\d[\d,]*) tokens and at session end", _text()).group(1))
        self.assertEqual(stated, _json("atrium/config.json")["capture"]["every_tokens"])

    def test_theme_count(self):
        stated = number(claim(r"The live page's (\w+)\s+themes", _text()).group(1))
        themes = _json("atrium/config.json")["live"]["board"]["theme"]
        self.assertEqual(stated, len(themes), f"README says {stated} themes; config has {list(themes)}")


class ReadmeAssistantClaims(unittest.TestCase):
    def test_model_and_context(self):
        text = claim(r"runs\s+`([^`]+)`\s+locally through Ollama \(8 GB GPU, (\d+)-token context\)", _text())
        self.assertEqual(text.group(1), _json("config.json")["models"]["chat"]["value"])
        self.assertEqual(int(text.group(2)), _json("brain.json")["limits"]["num_ctx"])

    def test_model_pulled_is_the_configured_one(self):
        pulled = re.findall(r"ollama pull (\S+)", _text())
        self.assertEqual(pulled, [_json("config.json")["models"]["chat"]["value"]])

    def test_entry_points_exist(self):
        for name in ("main.py", "tray.py"):
            self.assertTrue((ROOT / name).is_file(), name)
        self.assertIn("main.py", _text())

    def test_python_version_matches_ci(self):
        stated = claim(r"Python (3\.\d+)", _text()).group(1)
        ci = (ROOT / ".github" / "workflows" / "checks.yml").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"python-version:\s*'?([\d.]+)'?", ci).group(1), stated)


class ReadmeCommands(unittest.TestCase):
    """Every `.venv\\Scripts\\python.exe <script> --flag` in a code block names a real script and flags it accepts."""

    def commands(self):
        blocks = re.findall(r"^```powershell\n(.*?)^```", _text(), re.M | re.S)
        found = []
        for line in "\n".join(blocks).splitlines():
            m = re.match(r"\.venv\\Scripts\\python\.exe\s+(.*)", line.strip())
            if m:
                found.append(m.group(1).split())
        return found

    def test_script_commands_resolve(self):
        scripts = [c for c in self.commands() if c[0].endswith(".py")]
        self.assertGreaterEqual(len(scripts), 4)
        for argv in scripts:
            path = ROOT / argv[0].replace("\\", "/")
            self.assertTrue(path.is_file(), f"README runs {argv[0]}, which does not exist")
            source = path.read_text(encoding="utf-8")
            for flag in [a for a in argv[1:] if a.startswith("--")]:
                self.assertIn(f'"{flag}"', source, f"{argv[0]} does not define {flag}")

    def test_module_commands_resolve(self):
        modules = [c[1] for c in self.commands() if c[0] == "-m" and (ROOT / c[1]).is_dir()]  # not pip
        self.assertIn("atrium", modules)
        for module in modules:
            self.assertTrue((ROOT / module / "__main__.py").is_file(), f"python -m {module} has no __main__.py")
        live = next(c for c in self.commands() if c[:2] == ["-m", "atrium"])
        self.assertIn(live[2], (ROOT / "atrium" / "__main__.py").read_text(encoding="utf-8"))
        self.assertIn(f'"{live[3]}"', (ROOT / "atrium" / "__main__.py").read_text(encoding="utf-8"))

    def test_backticked_repo_paths_exist(self):
        missing = []
        for token in TICKED.findall(FENCE.sub("", _text())):
            if re.fullmatch(r"[\w./-]+\.(?:py|json|md|ps1|yml)", token) and not token.startswith("demo/results/"):
                if not (ROOT / token).exists():
                    missing.append(token)
        self.assertEqual(missing, [], "README names files that do not exist")


if __name__ == "__main__":
    unittest.main()
