"""keats/dom.py: the small HTML tree. Pure strings in, nodes out; no files, no network.

    python tests/test_keats_dom.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from keats.dom import Node, Tree  # noqa: E402


def sel(html, *queries):
    return list(Tree(html).root.select(list(queries)))


class TreeTests(unittest.TestCase):
    def test_empty_input_has_no_children(self):
        root = Tree("").root
        self.assertEqual(root.children, [])
        self.assertEqual(root.text(), "")
        self.assertEqual(list(root.select([{"tag": "a"}])), [])

    def test_normal_nesting_and_text(self):
        root = Tree("<div><p>one</p><p>two <b>bold</b></p></div>").root
        div = root.children[0]
        self.assertEqual(div.tag, "div")
        self.assertEqual([c.tag for c in div.children], ["p", "p"])
        self.assertEqual(div.text().split(), ["one", "two", "bold"])

    def test_void_elements_do_not_swallow_siblings(self):
        root = Tree("<p>a<br>b<img src=x>c</p>").root
        p = root.children[0]
        self.assertEqual([c.tag if isinstance(c, Node) else c for c in p.children],
                         ["a", "br", "b", "img", "c"])
        self.assertEqual(p.children[3].attrs, {"src": "x"})

    def test_self_closing_non_void_tag_is_closed(self):
        root = Tree("<div/><p>after</p>").root
        self.assertEqual([c.tag for c in root.children], ["div", "p"])
        self.assertEqual(root.children[0].children, [])

    def test_malformed_unclosed_tags_do_not_raise(self):
        root = Tree("<div><span>text").root
        self.assertEqual(root.text(), "text")
        self.assertEqual(root.children[0].children[0].tag, "span")

    def test_stray_end_tag_is_ignored(self):
        root = Tree("</b><p>x</p></i>").root
        self.assertEqual([c.tag for c in root.children], ["p"])
        self.assertEqual(root.text(), "x")

    def test_mismatched_end_tag_closes_inner_elements(self):
        root = Tree("<div><b>x</div>y").root
        self.assertEqual([c if isinstance(c, str) else c.tag for c in root.children], ["div", "y"])

    def test_valueless_attribute_becomes_empty_string_and_charrefs_convert(self):
        root = Tree('<input disabled><a href="/x?a=1&amp;b=2">&lt;go&gt;</a>').root
        self.assertEqual(root.children[0].attrs, {"disabled": ""})
        a = root.children[1]
        self.assertEqual(a.attrs["href"], "/x?a=1&b=2")
        self.assertEqual(a.text(), "<go>")


class SelectTests(unittest.TestCase):
    HTML = ('<div class="a"><a href="/f/1.pdf">one</a>'
            '<section><a href="/g/2.docx" class="res">two</a></section></div>')

    def test_select_by_single_tag_string_finds_nested_in_document_order(self):
        self.assertEqual([n.text() for n in sel(self.HTML, {"tag": "a"})], ["one", "two"])

    def test_tag_list_matches_any(self):
        self.assertEqual([n.tag for n in sel(self.HTML, {"tag": ["section", "div"]})],
                         ["div", "section"])

    def test_attr_patterns_are_regex_and_all_must_match(self):
        hits = sel(self.HTML, {"tag": "a", "attrs": {"href": r"\.docx$", "class": "res"}})
        self.assertEqual([n.text() for n in hits], ["two"])
        self.assertEqual(sel(self.HTML, {"tag": "a", "attrs": {"href": r"\.docx$", "class": "nope"}}), [])

    def test_missing_attribute_is_treated_as_empty_string(self):
        self.assertEqual(len(sel(self.HTML, {"tag": "a", "attrs": {"title": "^$"}})), 2)
        self.assertEqual(sel(self.HTML, {"tag": "a", "attrs": {"title": "x"}}), [])

    def test_multiple_queries_are_ored_and_empty_queries_match_nothing(self):
        hits = sel(self.HTML, {"tag": "section"}, {"tag": "a", "attrs": {"href": r"\.pdf"}})
        self.assertEqual(sorted(n.tag for n in hits), ["a", "section"])
        self.assertEqual(sel(self.HTML), [])

    def test_empty_query_dict_matches_every_element(self):
        self.assertEqual(len(sel(self.HTML, {})), 4)


if __name__ == "__main__":
    unittest.main()
