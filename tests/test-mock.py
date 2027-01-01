#!/usr/bin/env python3
"""Select the mock suite from an explicit expected driver curve ABI."""

import argparse
import os
import pathlib
import subprocess
import sys

CURVE_ABIS = ("base", "vectors")
# These identify the expanded public curve API, not the older internal
# vector programming helpers that are present in both driver revisions.
VECTOR_MARKERS = ("enum it87_curve_engine", "CURVE_NATIVE_ADD",
                  "show_curve(", "set_curve(")


def mock_script(source, curve_abi):
    if curve_abi not in CURVE_ABIS:
        raise ValueError("Curve ABI must be base or vectors")

    present = [marker for marker in VECTOR_MARKERS if marker in source]
    if curve_abi == "base":
        if present:
            raise ValueError("Expected base curve ABI, found expanded curve "
                             f"markers: {', '.join(present)}")
        return "test-pwm.py"

    if not present:
        raise ValueError("Expected expanded curve ABI, but no curve markers "
                         "were found; refusing to skip vector regression")
    # test-vector.py already executes the complete PWM regression.
    # A missing/changed helper or failed assertion must fail the job.
    return "test-vector.py"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=pathlib.Path)
    parser.add_argument("--curve-abi", choices=CURVE_ABIS, required=True)
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    parser.add_argument("--sanitize", action="store_true")
    parser.add_argument("--check-only", action="store_true",
                        help="validate the ABI contract without compiling")
    args = parser.parse_args()

    try:
        test = mock_script(args.source.read_text(), args.curve_abi)
    except ValueError as exc:
        parser.error(str(exc))

    if args.check_only:
        print(f"Curve ABI: {args.curve_abi}; selected {test}")
        return

    print(f"Curve ABI: {args.curve_abi}; running {test}", flush=True)
    cmd = [sys.executable, str(pathlib.Path(__file__).with_name(test)),
           str(args.source), "--cc", args.cc]
    if args.sanitize:
        cmd.append("--sanitize")
    raise SystemExit(subprocess.run(cmd).returncode)


if __name__ == "__main__":
    main()
