#!/usr/bin/env python3
"""Check source comments for external links and unapproved inline suppressions."""

import argparse
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tokenize
from typing import NamedTuple


EXTENSIONS = {".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
URL = re.compile(r"\bhttps?://[^\s/*<>#][^\s<>#]*", re.I)
LICENSE = re.compile(r"(?:SPDX-License-Identifier:|Copyright\b|Licensed under\b|MIT License\b)", re.I)
SUPPRESSION = re.compile(
    r"(?<![\w-])(?:eslint-disable(?:-next-line|-line)?|@ts-(?:ignore|expect-error|nocheck)"
    r"|noqa|nolint|type:\s*ignore|pragma:\s*no\s*cover)\b", re.I
)
REGEXP = re.compile(r"/(?:\\.|[^/\\\n\[]|\[(?:\\.|[^\]\\\n])*\])+/[a-z]*")
TOKEN = re.compile(r"\s+|[\w$]+|\+\+|--|.")


class Comment(NamedTuple):
    line: int
    text: str
    header: bool


def python_comments(source):
    header = True
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield Comment(token.start[0], token.string, header)
        elif token.type != tokenize.NL:
            header = False


JSX_OPEN = re.compile(r"<(?:>|(?!const\s+)[a-zA-Z_$][\w$.:-]*(?!\s*(?:extends\b|=))(?=[\s/<>]))")
TSX_GENERIC_START = re.compile(r"<([a-zA-Z_$][\w$]*)\s*>\s*\(")
JS_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
TEMPLATE_PART = re.compile(r"(?:\\[\s\S]|[^$`\\]|\$(?!\{))+")
JSX_TEXT = re.compile(r"[^{<]+")
WS_OR_COMMENT = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)*", re.S)


def skip_quoted(source: str, pos: int) -> int:
    quote = source[pos]
    pos += 1
    while pos < len(source) and source[pos] != quote:
        if quote != "`" and source[pos] in "\r\n":
            return -1
        pos += 2 if source[pos] == "\\" else 1
    return pos + 1 if pos < len(source) else -1


def skip_jsx_open_tag(source: str, pos: int) -> tuple:
    braces = 0
    angles = 0
    while pos < len(source):
        char = source[pos]
        if braces and char == "/" and (comment := JS_COMMENT.match(source, pos)):
            pos = comment.end()
            continue
        if char in "'\"`":
            pos = skip_quoted(source, pos)
            if pos < 0:
                return len(source), False
            continue
        if char == "{":
            braces += 1
        elif char == "}" and braces:
            braces -= 1
        elif braces == 0:
            if char == "<":
                angles += 1
            elif char == ">" and angles and source[pos - 1] != "=":
                angles -= 1
            elif angles == 0 and source.startswith("/>", pos):
                return pos + 2, True
            elif angles == 0 and char == ">":
                return pos + 1, False
        pos += 1
    return pos, False


def has_closing_jsx_tag(source: str, pos: int, tag: str) -> bool:
    pattern = re.compile(rf"</\s*{re.escape(tag)}\s*>|<{re.escape(tag)}(?=[\s/><])")
    depth = 1
    while match := pattern.search(source, pos):
        if source.startswith("</", match.start()):
            depth -= 1
            if depth == 0:
                return True
            pos = match.end()
        else:
            pos, self_closing = skip_jsx_open_tag(source, match.end())
            if not self_closing:
                depth += 1
    return False


def is_tsx_return_type(source: str, pos: int, allow_call_signature: bool) -> bool:
    depth = 0
    has_type = False
    while pos < len(source):
        pos = WS_OR_COMMENT.match(source, pos).end()
        if pos >= len(source) or source.startswith(("</", "/>"), pos):
            return False
        char = source[pos]
        if char in "'\"`":
            pos = skip_quoted(source, pos)
            if pos < 0:
                return False
            has_type = True
            continue
        if depth == 0:
            if source.startswith("=>", pos):
                return has_type
            if char in ";,}":
                return allow_call_signature and has_type
            if char in "=)]":
                return False
        depth += (char in "([{") - (char in ")]}")
        has_type = True
        pos += 1
    return False


def is_tsx_generic(source: str, pos: int) -> bool:
    start = TSX_GENERIC_START.match(source, pos)
    if not start:
        return False
    tag = start.group(1)
    pos = start.end()
    depth = 1
    while pos < len(source):
        char = source[pos]
        if source.startswith(("</", "/>"), pos):
            return False
        if char == "/" and (comment := JS_COMMENT.match(source, pos)):
            pos = comment.end()
            continue
        if char in "'\"`":
            pos = skip_quoted(source, pos)
            if pos < 0:
                return False
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                next_pos = WS_OR_COMMENT.match(source, pos + 1).end()
                if source.startswith("=>", next_pos):
                    return True
                allow_call_signature = not has_closing_jsx_tag(source, pos + 1, tag)
                if allow_call_signature and (
                    (next_pos < len(source) and source[next_pos] in ";,}")
                    or ("\n" in source[pos + 1:next_pos] and not source.startswith(("</", "/>"), next_pos))
                ):
                    return True
                if next_pos >= len(source) or source[next_pos] != ":":
                    return False
                return is_tsx_return_type(source, next_pos + 1, allow_call_signature)
        pos += 1
    return False


def slash_comments(source, suffix):
    go = suffix == ".go"
    jsx = suffix in (".jsx", ".tsx", ".js")
    pos = 0
    line = 1
    header = True
    expression = True
    modes = ["code"]
    parens = []
    previous = ""
    while pos < len(source):
        start = pos
        char = source[pos]
        mode = modes[-1]
        if mode == "template":
            if char == "`":
                modes.pop()
                pos += 1
                expression = False
            elif source.startswith("${", pos):
                modes.append("code")
                pos += 2
                expression = True
            else:
                part = TEMPLATE_PART.match(source, pos)
                pos = part.end() if part else pos + 1
        elif mode == "text" and source.startswith("</", pos):
            modes.pop()
            pos = source.index(">", pos) + 1
            expression = False
        elif mode == "text" and (match := JSX_TEXT.match(source, pos)):
            pos = match.end()
        elif mode in ("tag", "type") and char == "<":
            modes.append("type")
            pos += 1
        elif mode == "type" and char == ">" and source[pos - 1] != "=":
            modes.pop()
            pos += 1
        elif mode == "tag" and source.startswith("/>", pos):
            modes.pop()
            pos += 2
            expression = False
        elif mode == "tag" and char == ">":
            modes[-1] = "text"
            pos += 1
        elif (jsx and (mode == "text" or (mode == "code" and expression))
              and JSX_OPEN.match(source, pos)
              and not (suffix == ".tsx" and mode == "code" and is_tsx_generic(source, pos))):
            header = False
            modes.append("tag")
            pos += 1
        elif source.startswith("//", pos) or (pos == 0 and source.startswith("#!")):
            pos = source.find("\n", pos)
            if pos == -1:
                pos = len(source)
            yield Comment(line, source[start:pos], header)
        elif source.startswith("/*", pos):
            pos = source.index("*/", pos + 2) + 2
            yield Comment(line, source[start:pos], header)
        elif char == "`" and not go:
            modes.append("template")
            header = False
            pos += 1
        elif char in "'\"`":
            header = expression = False
            pos += 1
            while pos < len(source) and source[pos] != char:
                pos += 2 if source[pos] == "\\" and char != "`" and mode != "tag" else 1
            pos += 1
        elif not go and char == "/" and expression and (match := REGEXP.match(source, pos)):
            header = expression = False
            pos = match.end()
        else:
            match = TOKEN.match(source, pos)
            pos = match.end()
            token = match.group()
            if not token.isspace():
                header = False
                expression = token in {
                    "(", "[", "{", "=", ":", ",", ";", "!", "?", "&", "|", "+", "-", "*",
                    "%", "~", "^", ">", "return", "throw", "case", "yield", "await", "typeof",
                    "}", "else", "do", "in", "of", "void", "delete", "instanceof", "new",
                }
                if token == "(":
                    parens.append(previous in {"if", "while", "for", "with"})
                elif token == ")" and parens:
                    expression = parens.pop()
                previous = token
                if token == "{":
                    modes.append("code")
                elif token == "}" and len(modes) > 1:
                    modes.pop()
        line += source.count("\n", start, pos)


def suppressed_rules(text):
    text = URL.sub("", text)
    for match in SUPPRESSION.finditer(text):
        kind = re.sub(r"\s+", " ", re.sub(r":\s*", ": ", match.group().lower()))
        tail = text[match.end():].strip().removesuffix("*/").strip()
        rules = ""
        if kind.startswith("eslint-disable"):
            rules = re.sub(r"\s+", " ", tail.partition("--")[0])
        elif kind in ("noqa", "nolint") and tail.startswith(":"):
            rules = tail[1:]
        elif kind == "type: ignore" and tail.startswith("["):
            rules = tail[1:].partition("]")[0]
        names = re.match(r"[\w@./-]+(?:[ \t]*,[ \t]*[\w@./-]+)*", rules.strip())
        if names:
            yield from re.split(r"\s*,\s*", names.group())
        else:
            yield kind


def violation(path, comment, allowed, license_header):
    line, text, header = comment
    rules = set(suppressed_rules(text))
    if rules:
        missing = sorted(rules - allowed)
        if missing:
            return "unapproved suppression: " + ", ".join(missing)
        return None
    if license_header or URL.search(text):
        return None
    if header and line == 1 and text.startswith("#!"):
        return None
    if header and path.suffix == ".py" and line <= 2 and re.match(
        r"#\s*(?:-\*-\s*)?coding[:=]\s*[-\w.]+(?:\s*-\*-)?\s*$", text
    ):
        return None
    if path.suffix == ".go" and re.match(r"//(?:go:(?:build|embed|generate)| \+build)\s+\S", text):
        return None
    if path.suffix not in (".go", ".py") and text.strip() == "// prettier-ignore":
        return None
    return "remove comment or link to the external constraint"


def inputs(files, base):
    if not base:
        for path in files:
            yield path, None
        return
    git = ["git", "--literal-pathspecs"]
    diff = git + [
        "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--relative",
        "--find-renames", "--diff-filter=AMR", "--merge-base",
    ]
    revisions = ["--end-of-options", base, "--"]
    output = subprocess.check_output(diff + ["--name-status", "-z"] + revisions + files)
    fields = iter(output.split(b"\0")[:-1])
    for status in fields:
        paths = [Path(os.fsdecode(next(fields)))]
        if status.startswith(b"R"):
            paths.append(Path(os.fsdecode(next(fields))))
        path = paths[-1]
        if path.suffix not in EXTENSIONS:
            continue
        if status == b"A":
            yield path, None
            continue
        patch = subprocess.check_output(diff + ["-U0", "--inter-hunk-context=0"] + revisions + paths)
        lines = set()
        for start, count in re.findall(rb"^@@ -[\d,]+ \+(\d+)(?:,(\d+))? @@", patch, re.M):
            lines.update(range(int(start), int(start) + int(count or 1)))
        if lines:
            yield path, lines
    untracked = subprocess.check_output(
        git + ["ls-files", "-z", "--others", "--exclude-standard", "--"] + files
    )
    for name in untracked.split(b"\0")[:-1]:
        yield Path(os.fsdecode(name)), None


def check(path, lines, allowed):
    if path.is_symlink():
        return
    if path.suffix == ".py":
        with tokenize.open(path) as stream:
            comments = python_comments(stream.read())
    else:
        comments = slash_comments(path.read_text(encoding="utf-8-sig"), path.suffix)
    next_license_line = None
    for comment in comments:
        line = comment.line
        line_comment = comment.text.startswith(("#", "//"))
        license_header = comment.header and (
            (line_comment and line == next_license_line)
            or LICENSE.match(comment.text.lstrip("#/*! \t\n")) is not None
        )
        next_license_line = line + 1 if license_header and line_comment else None
        if lines is not None:
            end = line + comment.text.count("\n")
            line = next((n for n in range(line, end + 1) if n in lines), None)
            if line is None:
                continue
        reason = violation(path, comment, allowed, license_header)
        if reason:
            yield f"{path}:{line}: {reason}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--diff", metavar="BASE",
                        help="check additions since the merge base with BASE, including untracked files")
    parser.add_argument("--allow-suppression", action="append", default=[], metavar="FILE:RULE")
    parser.add_argument("--allowlist", type=Path, help="one approved FILE:RULE per line")
    args = parser.parse_args()
    if not args.files and not args.diff:
        parser.error("provide files or --diff BASE")
    allowed = {}
    failed = False
    try:
        entries = args.allow_suppression
        if args.allowlist:
            entries.extend(args.allowlist.read_text(encoding="utf-8").splitlines())
        for entry in entries:
            if not entry.strip():
                continue
            name, _, rule = entry.strip().partition(":")
            if not name or not rule.strip():
                parser.error(f"expected FILE:RULE, got {entry!r}")
            allowed.setdefault(Path(name).absolute(), set()).add(rule.strip())
        for path, lines in inputs(args.files, args.diff):
            if path.suffix not in EXTENSIONS:
                continue
            for error in check(path, lines, allowed.get(path.absolute(), set())):
                print(error)
                failed = True
    except (OSError, SyntaxError, ValueError, tokenize.TokenError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
