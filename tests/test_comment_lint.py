import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CHECK = Path(__file__).resolve().parents[1] / "skills/setup-repo-guardrails/scripts/check_comments.py"


class CommentLintTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def check(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, str(CHECK), *args], cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        self.assertEqual(result.returncode, status, result.stdout)
        return result.stdout

    def test_reports_every_violation_with_path_and_line(self):
        self.write("client.py", "s = '# not a comment'  # narrate\n")
        self.write("view.tsx", "const url = 'https://example.com';\n// narrate\n")
        self.write("pkg.go", "package pkg\n/* no link\nhere */\n")
        output = self.check("client.py", "view.tsx", "pkg.go", status=1)
        for location in ("client.py:1:", "view.tsx:2:", "pkg.go:2:"):
            self.assertIn(location, output)
        self.assertEqual(len(output.splitlines()), 3)

    def test_directives_headers_and_links(self):
        self.write("tool.py", "#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"
                   "# SPDX-License-Identifier: MIT\n# https://example.com/issue/1\n")
        self.write("lib.py", "# coding: utf-8\n# Licensed under the MIT License\n")
        self.write("mod.ts", "/* Copyright 2026 Authors */\n// prettier-ignore\n"
                   "const x = 1; // see http://example.com/spec\n")
        self.write("app.go", "//go:build linux\n// +build linux\n\npackage app\n"
                   "//go:generate tool\n//go:embed data.txt\nvar data string\n"
                   "/* See\n * https://example.com/issue/2 */\n")
        self.check("tool.py", "lib.py", "mod.ts", "app.go")

    def test_license_headers_end_at_blank_lines_or_code(self):
        self.write("lib.py", "# Copyright 2026 Acme\n# All rights reserved.\n\n# narrate\n")
        self.write("lib.go", "// Copyright 2026 The Go Authors. All rights reserved.\n"
                   "// Use of this source code is governed by a BSD-style\n"
                   "// license that can be found in the LICENSE file.\n"
                   "package lib // narrate\n")
        output = self.check("lib.py", "lib.go", status=1)
        self.assertEqual([line.split(": ")[0] for line in output.splitlines()], ["lib.py:4", "lib.go:4"])

    def test_license_continuation_still_requires_suppression_approval(self):
        self.write("lib.py", "# Copyright 2026 Acme\n# noqa: F401\n")
        self.assertIn("lib.py:2: unapproved suppression: F401", self.check("lib.py", status=1))

    def test_diff_accepts_continuation_of_unchanged_license(self):
        self.git("init")
        self.write("lib.py", "# Copyright 2026 Acme\n")
        self.commit_base()
        self.write("lib.py", "# Copyright 2026 Acme\n# All rights reserved.\n")
        self.check("--diff", "HEAD")

    def test_coverage_approval_ignores_extra_spaces(self):
        self.write("a.py", "x = 1  # pragma:  no  cover\n")
        self.assertIn("unapproved suppression: pragma: no cover", self.check("a.py", status=1))
        self.check("a.py", "--allow-suppression", "a.py:pragma: no cover")

    def test_approved_python_rules_and_unapproved_codes(self):
        self.write("a.py", "x = 1  # noqa: F401, E501\ny = 0  # type: ignore[attr-defined]\n")
        args = ["a.py", "--allow-suppression", "a.py:attr-defined", "--allow-suppression", "a.py:F401"]
        self.assertIn("E501", self.check(*args, status=1))
        self.check(*args, "--allow-suppression", "a.py:E501")

    def test_link_path_is_not_a_suppression(self):
        self.write("a.ts", "// https://example.org/rules/eslint-disable\n")
        self.check("a.ts")

    def test_rejects_lookalikes(self):
        self.write("tool.py", "n = 3\n#! later\n# https://\n# Copyright joke\n")
        self.write("app.go", "//go:builder\n// prettier-ignore-this\n")
        output = self.check("tool.py", "app.go", status=1)
        self.assertEqual(len(output.splitlines()), 5)

    def test_literals_are_not_comments(self):
        self.write("a.py", '"""a\n# noqa\n"""\nurl = "https://example.com/#fragment"\n')
        self.write("b.go", 'package b\nvar s = `raw\\`\nvar t = `//nolint\n/* text */`\n'
                   'var u = "\\" // text"\n')
        self.check("a.py", "b.go")
        files = ["a." + ext for ext in ("ts", "tsx", "js", "jsx", "mjs", "cjs")]
        for name in files:
            self.write(name, r'''const pattern = /[//]|\/*/g;
if (ok) /[//]/.test(s);
const t = `// eslint-disable
\` /* text */ ${'// ok'}`;
const s = "https://example.com/\" // text";
''')
        self.check(*files)

    def test_regex_literals_after_block_and_else(self):
        self.write("a.js", "if (ok) { foo(); }\n/[/*]/.test(s);\n"
                   "if (ok) foo();\nelse /[//]/.test(s);\n")
        self.check("a.js")

    def test_template_expressions_contain_real_code(self):
        self.write("app.ts", "const s = `a ${`b ${{x: 1}.x /* narrate */}`} // text`;\n"
                   "const n = 6 / 2; // narrate\n")
        output = self.check("app.ts", status=1)
        self.assertIn("app.ts:1:", output)
        self.assertIn("app.ts:2:", output)

    def test_links_do_not_authorize_suppressions(self):
        cases = {
            "app.py": ["# noqa", "# type: ignore", "# pragma: no cover"],
            "app.ts": ["// eslint-disable-next-line", "/* eslint-disable",
                       "// @ts-expect-error", "// @ts-ignore", "// @ts-nocheck"],
            "app.go": ["//nolint:errcheck"],
        }
        for name, comments in cases.items():
            for comment in comments:
                for suffix in ("", " https://example.com"):
                    with self.subTest(comment=comment, suffix=suffix):
                        end = " */" if comment.startswith("/*") else ""
                        self.write(name, comment + suffix + end + "\n")
                        self.assertIn("suppression", self.check(name, status=1))

    def test_suppression_after_url_fragment(self):
        self.write("a.py", "x = 1  # https://example.org/#noqa\n")
        self.assertIn("suppression", self.check("a.py", status=1))

    def test_exceptions_are_per_file_and_rule(self):
        self.write("a.go", "//nolint:errcheck,unused\n")
        self.write("b.go", "//nolint:errcheck\n")
        self.write("a.py", "x = 1  # type: ignore\n")
        self.write("b.ts", "// @ts-expect-error\n")
        self.write("allow", "a.go:errcheck\na.py:type: ignore\nb.ts:@ts-expect-error\n")
        args = ["--allowlist", "allow", "a.go", "a.py", "b.ts"]
        output = self.check(*args, "b.go", status=1)
        self.assertIn("unused", output)
        self.assertIn("b.go:1:", output)
        self.check(*args, "--allow-suppression", "a.go:unused")

    def test_url_does_not_hide_a_second_rule(self):
        self.write("a.ts", "// eslint-disable-next-line no-alert, no-console -- https://example.com\n")
        args = ["a.ts", "--allow-suppression", "a.ts:no-alert"]
        self.assertIn("no-console", self.check(*args, status=1))
        self.check(*args, "--allow-suppression", "a.ts:no-console")

    def git(self, *args):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args],
                       check=True, cwd=self.root, capture_output=True)

    def commit_base(self):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=t@example.com",
                 "-c", "commit.gpgSign=false", "commit", "-m", "base")

    def test_diff_checks_new_lines_with_full_lexical_context(self):
        self.git("init")
        self.write("old file.py", "# legacy\ns = '''\n'''\n")
        self.write("old.ts", "/* legacy\n */\n")
        self.commit_base()
        self.write("old file.py", "# legacy\ns = '''\n# literal\n'''\n# https://example.com\n")
        self.check("--diff", "HEAD")
        self.write("old.ts", "/* legacy\n new narration\n */\n")
        self.write("new.go", "package main\n// narrate\n")
        self.git("add", "new.go")
        self.write("old file.py", "# legacy\ns = '''\n# literal\n'''\n# new\n")
        output = self.check("--diff", "HEAD", status=1)
        self.assertIn("old file.py:5:", output)
        self.assertIn("old.ts:2:", output)
        self.assertIn("new.go:2:", output)
        self.assertEqual(len(output.splitlines()), 3)

    def test_jsx_text_is_not_a_comment_but_expressions_can_have_comments(self):
        self.write("view.tsx", """const id = <T,>(x: T) => x;
const choose = <T extends object>(x: T) => x; const node = <p>Don't parse // text
<a href="https://example.com">/* text */</a>
{items.map(x => <span>{x /* narrate */}</span>)}</p>;
const tail = 1; // narrate
""")
        output = self.check("view.tsx", status=1)
        self.assertEqual(len(output.splitlines()), 2)
        self.assertIn("view.tsx:4:", output)
        self.assertIn("view.tsx:5:", output)

    def test_tsx_parenthesized_text_before_callback_keeps_trailing_suppression(self):
        self.write("view.tsx", """const el = <div>
  (Note: don't click)
  <Button onClick={() => save()} />
</div>;
// @ts-ignore
""")
        self.assertEqual(self.check("view.tsx", status=1),
                         "view.tsx:5: unapproved suppression: @ts-ignore\n")

    def test_tsx_parenthesized_text_before_callback_is_still_jsx_text(self):
        self.write("view.tsx", """const el = <div>
  (optional) // text
  <Button onClick={() => save()} />
</div>;
""")
        self.check("view.tsx")

    def test_tsx_generic_signatures_do_not_hide_comments(self):
        for signature in ("const fn = <const T>(x: T) => x;", "type Fn = <T = string>(x: T) => T;"):
            with self.subTest(signature=signature):
                self.write("fn.tsx", signature + " // narrate should be caught\n")
                self.assertIn("fn.tsx:1: remove comment", self.check("fn.tsx", status=1))

    def test_tsx_single_type_parameter_keeps_following_comments(self):
        for signature in ("type G = <T>(x: T) => T;",
                          "const id = <T>(x: T): T => x;",
                          "type G = <T>(x: (T), tag: ')' | `(`) => T;",
                          "type G = <T>(x: T /* don't */) => T;",
                          "type G = <Item>(x: { a: Item; b: List<Item> }) => Item;",
                          "type G = <T>(x: T) /* https://example.com */ => T;",
                          "type G = <T>(x: T) // https://example.com\n=> T;",
                          "const id = <T>(x: T): T /* https://example.com */ => x;",
                          "const id = <T>(x: T) /* https://example.com */ : { a: T } => ({ a: x });"):
            with self.subTest(signature=signature):
                self.write("fn.tsx", signature + "\n// add one\n")
                expected_line = signature.count("\n") + 2
                self.assertIn(f"fn.tsx:{expected_line}: remove comment", self.check("fn.tsx", status=1))

    def test_tsx_generic_arrow_flags_narration_comment_before_arrow(self):
        self.write("fn.tsx", "type G = <T>(x: T) /* narrate */ => T;\n")
        self.assertEqual(
            self.check("fn.tsx", status=1),
            "fn.tsx:1: remove comment or link to the external constraint\n",
        )

    def test_tsx_generic_call_signatures_keep_trailing_suppressions(self):
        cases = (
            "interface Foo { <T>(x: T): T; }\n// @ts-ignore\n",
            "interface Foo { <T>(x: T); }\n// @ts-ignore\n",
            "interface Foo { <T>(x: T)\n<U>(x: U) }\n// @ts-ignore\n",
            'import React from "react"\ninterface Foo { <T>(x: T): T }\n// @ts-ignore\n',
            "export default function render(fn: { <T>(x: T): T }) {}\n// @ts-ignore\n",
            "type Foo = { <T>(x: T): T };\n// @ts-ignore\n",
            "type Foo = { <T>(x: T) };\n// @ts-ignore\n",
            "const fn: { <T>(x: T): T } = id;\n// @ts-ignore\n",
            "interface Foo {\n  <T>(x: T): Promise<T>\n  <U>(y: U): { a: U; b: string };\n}\n// @ts-ignore\n",
            "interface Foo { new <T>(x: T): Foo<T>; }\n// @ts-ignore\n",
            "interface Foo { <T>(x: T) /* https://example.com */ : T; }\n// @ts-ignore\n",
            "interface Foo { <Item>(x: Item): Item; }\n// @ts-ignore\nconst el = <Item>hello</Item>;\n",
            "interface Foo { <Item>(x: Item): Item; }\n// @ts-ignore\nconst el = <Item<string>>hello</Item>;\n",
        )
        for text in cases:
            with self.subTest(text=text):
                self.write("fn.tsx", text)
                expected_line = text.splitlines().index("// @ts-ignore") + 1
                self.assertEqual(
                    self.check("fn.tsx", status=1),
                    f"fn.tsx:{expected_line}: unapproved suppression: @ts-ignore\n",
                )

    def test_tsx_parenthesized_colon_text_stays_jsx_text(self):
        self.write("view.tsx", """const el = <div>
  (optional): text // not a comment
  <Button onClick={() => save()} />
</div>;
const nested = <span>{<div>(optional): foo; bar // not a comment</div>}</span>;
type Foo = { <T>(x: T): T }
function render(items: string[]) {
  const inline = <span>(optional) // text</span>;
  const nestedSame = <span>(optional) <span a=">" /> <span>inner</span> // text</span>;
  const list = [<i />, <span>(optional), foo // text</span>];
  return items.map(item => <span>(optional): foo; bar // text</span>);
}
""")
        self.check("view.tsx")

    def test_tsx_generic_components_keep_attribute_and_trailing_comments(self):
        self.write("view.tsx", """const node = <div>
  <List<string>
    // narrate
    items={items} />
  <Action<Plan, Result>
    // @ts-ignore
    run={run} />
  <p>(optional) // text</p>
</div>;
// add one
""")
        output = self.check("view.tsx", status=1)
        self.assertEqual(len(output.splitlines()), 3)
        self.assertIn("view.tsx:3: remove comment", output)
        self.assertIn("view.tsx:6: unapproved suppression: @ts-ignore", output)
        self.assertIn("view.tsx:10: remove comment", output)

    def test_diff_recognizes_renames_and_local_additions(self):
        self.git("init")
        self.write("old.js", "// legacy\nconst n = 1;\n")
        self.commit_base()
        self.git("mv", "old.js", "moved.js")
        self.write("moved.js", "// legacy\nconst n = 1;\n// new\n")
        self.write("local.py", "# new\n")
        output = self.check("--diff", "HEAD", status=1)
        self.assertEqual(len(output.splitlines()), 2)
        self.assertIn("moved.js:3:", output)
        self.assertIn("local.py:1:", output)
