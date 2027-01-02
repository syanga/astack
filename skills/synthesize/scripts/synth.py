"""Keep research sources, what was read in them, and what was found in a private local library."""

import sys

if sys.version_info < (3, 10):
    sys.stderr.write("synth.py needs Python 3.10 or newer, and this is Python {}.{}\n".format(*sys.version_info[:2]))
    sys.exit(2)

import argparse
import json
import os

from synthlib import Refusal, assign, intake, links, report, root, search, semantic, upkeep

MODULES = (root, intake, search, assign, links, upkeep, report, semantic)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal(2, "{} ({} --help shows the usage)".format(message, self.prog))


def parser():
    result = Parser(prog="synth.py", description=__doc__)
    commands = result.add_subparsers(dest="command", required=True, metavar="command")
    for module in MODULES:
        module.register(commands)
    return result


def main():
    os.umask(0o077)
    try:
        arguments = parser().parse_args()
        output, code = arguments.run(arguments), 0
    except Refusal as refusal:
        output, code = {"error": str(refusal), **refusal.details}, refusal.code
    except OSError as error:
        output, code = {"error": "cannot use {}: {}".format(error.filename, error.strerror)}, 6
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
