#!/usr/bin/env python3
"""Fail when published pages or metadata contain an AI reference.

Scans visitor-facing text and the fields search engines and social previews
read: HTML text, alt text, titles, aria-labels, meta descriptions, Open Graph
and Twitter text, JSON-LD, robots.txt, sitemap.xml, captions, and other
published text (Markdown, JSON, YAML, plain text, subtitles, SVG).

Does not scan code identifiers or class names. CSS and JavaScript are
scanned only where a visitor can read them (CSS content values and quoted
script text). README and this script are not page copy. A real false positive
(a name, a place, a quoted historical line) can be listed in
.github/ai-term-allowlist.txt.

Usage: python3 check_no_ai.py [--root .] [--allowlist path]
"""

import argparse
import os
import re
import sys
from html.parser import HTMLParser

SKIP_DIRS = {".git", ".github", ".vercel", "node_modules"}
SKIP_BASENAMES = {"readme.md", "contributing.md", "package.json", "package-lock.json", "yarn.lock"}
TEXT_EXTENSIONS = {
    ".csv", ".htm", ".html", ".json", ".md", ".mdx", ".srt", ".svg", ".txt", ".vtt",
    ".xml", ".yaml", ".yml",
}
# Attributes a visitor, crawler, or social preview can read. Not class, id, or style.
PUBLISHED_ATTRS = {
    "alt", "title", "aria-label", "aria-description", "placeholder", "content",
    "value", "href", "src", "srcset", "poster", "cite",
}

# Longer phrases are listed first so a hit can be reported as the phrase.
PATTERNS = [
    ("powered by AI", re.compile(r"\bpowered\s+by\s+ai\b", re.I)),
    ("artificial intelligence", re.compile(r"\bartificial\s+intelligence\b", re.I)),
    ("machine learning", re.compile(r"\bmachine\s+learning\b", re.I)),
    ("large language model", re.compile(r"\blarge\s+language\s+models?\b", re.I)),
    ("AI-first", re.compile(r"\bai[\s-]*first\b", re.I)),
    ("AI-powered", re.compile(r"\bai[\s-]*powered\b", re.I)),
    ("AI-driven", re.compile(r"\bai[\s-]*driven\b", re.I)),
    ("A.I.", re.compile(r"\bA\s*\.\s*I\s*\.", re.I)),
    ("ChatGPT", re.compile(r"\bchatgpt\b", re.I)),
    ("chatbot", re.compile(r"\bchat\s*bots?\b", re.I)),
    ("genAI", re.compile(r"\bgenai\b", re.I)),
    ("Grok", re.compile(r"\bgrok\b", re.I)),
    ("Claude", re.compile(r"\bclaude\b", re.I)),
    ("OpenAI", re.compile(r"\bopenai\b", re.I)),
    ("LLM", re.compile(r"\bllms?\b", re.I)),
    ("generative", re.compile(r"\bgenerative\b", re.I)),
    ("GPT", re.compile(r"\bgpt(?:-\d+(?:\.\d+)?)?\b", re.I)),
    ("AI", re.compile(r"\bai\b", re.I)),
]

STRING_RE = re.compile(r"""(?P<q>['"`])(?P<body>(?:\\.|(?!(?P=q)).)*)(?P=q)""", re.S)
CSS_CONTENT_RE = re.compile(r"""content\s*:\s*(?P<q>['"])(?P<body>(?:\\.|(?!(?P=q)).)*)(?P=q)""", re.S)


class PublishedText(HTMLParser):
    """Collect visitor-facing copy and metadata, skipping style and script source."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text_parts = []
        self.segments = []  # (kind, text)
        self._skip = None
        self._jsonld = False
        self._buf = []

    def _take_attrs(self, attrs):
        for key, val in attrs:
            if not val:
                continue
            if key.lower() in PUBLISHED_ATTRS:
                self.segments.append((key.lower(), val))

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs)

    def _open(self, tag, attrs):
        self._take_attrs(attrs)
        if tag in ("script", "style"):
            kind = (attrs_type(attrs) == "application/ld+json")
            if tag == "script" and kind:
                self._jsonld = True
                self._buf = []
            else:
                self._skip = tag
                self._buf = []
            return
        # Keep words on either side of a tag from gluing together.
        self.text_parts.append(" ")

    def handle_endtag(self, tag):
        if self._jsonld and tag == "script":
            self.segments.append(("json-ld", "".join(self._buf)))
            self._jsonld = False
            self._buf = []
            return
        if self._skip == tag:
            raw = "".join(self._buf)
            if tag == "style":
                for match in CSS_CONTENT_RE.finditer(raw):
                    body = match.group("body").strip()
                    if body:
                        self.segments.append(("css", body))
            else:
                for match in STRING_RE.finditer(raw):
                    body = match.group("body").strip()
                    if body:
                        self.segments.append(("script", body))
            self._skip = None
            self._buf = []
            return
        self.text_parts.append(" ")

    def handle_data(self, data):
        if self._jsonld or self._skip:
            self._buf.append(data)
        else:
            self.text_parts.append(data)

    def finish(self):
        visible = "".join(self.text_parts)
        if visible.strip():
            self.segments.insert(0, ("text", visible))
        return self.segments


def attrs_type(attrs):
    for key, val in attrs:
        if key.lower() == "type":
            return (val or "").lower()
    return ""


def find_terms(text):
    found = []
    for label, cre in PATTERNS:
        for match in cre.finditer(text):
            found.append((match.start(), match.end(), label, match.group()))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    kept = []
    for start, end, label, group in found:
        if any(start >= kept_start and end <= kept_end for kept_start, kept_end, _, _ in kept):
            continue
        kept.append((start, end, label, group))
    return kept


def load_allowlist(path):
    rules = []
    if not path or not os.path.isfile(path):
        return rules, []
    errors = []
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            scope = None
            pattern = raw
            if "::" in raw:
                scope, pattern = raw.split("::", 1)
                scope = scope.strip().replace("\\", "/")
                pattern = pattern.strip()
            if not pattern:
                errors.append(f"{path}:{lineno}: empty allowlist pattern")
                continue
            try:
                cre = re.compile(pattern, re.I)
            except re.error as exc:
                errors.append(f"{path}:{lineno}: invalid allowlist regex ({exc})")
                continue
            rules.append((scope, cre))
    return rules, errors


def allowed(rules, rel, text, start, end):
    rel = rel.replace("\\", "/")
    for scope, cre in rules:
        if scope and scope != rel:
            continue
        for match in cre.finditer(text):
            if match.start() < end and match.end() > start:
                return True
    return False


def line_of(raw, snippet):
    """Return a line number only when the match text occurs once.

    A repeated word would otherwise be pinned to the first hit, which can be
    a different sentence from the one in the report.
    """
    if not raw or not snippet:
        return None
    lowered = raw.lower()
    needle = snippet.lower()
    first = lowered.find(needle)
    if first < 0 or lowered.find(needle, first + 1) != -1:
        return None
    return raw.count("\n", 0, first) + 1


def published_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
        for name in filenames:
            if name.lower() in SKIP_BASENAMES:
                continue
            path = os.path.join(dirpath, name)
            ext = os.path.splitext(name)[1].lower()
            if ext in TEXT_EXTENSIONS or ext in {".css", ".js"}:
                yield path


def segments_for(path, raw):
    ext = os.path.splitext(path)[1].lower()
    if ext in {".html", ".htm"}:
        parser = PublishedText()
        parser.feed(raw)
        return parser.finish()
    if ext == ".css":
        return [("css", match.group("body")) for match in CSS_CONTENT_RE.finditer(raw) if match.group("body").strip()]
    if ext == ".js":
        return [("script", match.group("body")) for match in STRING_RE.finditer(raw) if match.group("body").strip()]
    return [("text", raw)]


def check(root, allowlist_path):
    root = os.path.abspath(root)
    rules, errors = load_allowlist(allowlist_path)
    files = sorted(published_files(root))
    for path in files:
        rel = os.path.relpath(path, root).replace("\\", "/")
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        for kind, text in segments_for(path, raw):
            for start, end, label, group in find_terms(text):
                if allowed(rules, rel, text, start, end):
                    continue
                window = text[max(0, start - 45):min(len(text), end + 45)]
                snippet = " ".join(window.split())
                line = line_of(raw, group)
                where = f"{rel}:{line}" if line else rel
                errors.append(f"{where}: {label} in {kind}: {snippet}")
    return files, errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--allowlist", default=None, help="defaults to .github/ai-term-allowlist.txt under --root")
    args = parser.parse_args()
    allowlist = args.allowlist or os.path.join(args.root, ".github", "ai-term-allowlist.txt")
    files, errors = check(args.root, allowlist)
    for error in errors:
        print(f"error: {error}")
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::error::{error}")
    print(f"\nChecked {len(files)} published file(s): {len(errors)} AI reference(s).")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
