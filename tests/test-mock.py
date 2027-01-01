#!/usr/bin/env python3
"""Select the mock suites from an explicit expected driver curve ABI."""

import argparse
import os
import pathlib
import subprocess
import sys

CURVE_ABIS = ("base", "vectors", "coordinates")
# These identify the expanded public curve API, not the older internal
# vector programming helpers that are present in all driver revisions.
VECTOR_MARKERS = ("enum it87_curve_engine", "CURVE_NATIVE_ADD",
                  "show_curve(", "set_curve(")
# Coordinates add staged programming, a point compiler and separate
# sysfs draft handlers. The caller must explicitly request this ABI.
COORDINATE_MARKERS = ("struct it87_curve_image {",
                      "struct it87_curve_points {",
                      "it87_curve_compile_points(",
                      "show_curve_point(", "set_curve_point(")


def mock_scripts(source, curve_abi):
    if curve_abi not in CURVE_ABIS:
        raise ValueError("Curve ABI must be base, vectors or coordinates")

    vectors = [marker for marker in VECTOR_MARKERS if marker in source]
    coordinates = [marker for marker in COORDINATE_MARKERS if marker in source]

    if curve_abi == "base":
        if vectors or coordinates:
            raise ValueError("Expected base curve ABI, found expanded curve "
                             f"markers: {', '.join(vectors + coordinates)}")
        return ("test-pwm.py",)

    if curve_abi == "vectors":
        if coordinates:
            raise ValueError("Expected vector-only curve ABI, found coordinate "
                             "markers; use coordinates for the staged ABI")
        if not vectors:
            raise ValueError("Expected expanded curve ABI, but no curve markers "
                             "were found; refusing to skip vector regression")
        # A partial vector implementation must still run the full test.
        return ("test-vector.py",)

    missing = [marker for marker in VECTOR_MARKERS + COORDINATE_MARKERS
               if marker not in source]
    if missing:
        raise ValueError("Expected coordinate curve ABI, missing markers: "
                         + ", ".join(missing))
    # test-vector.py already executes the complete PWM regression.
    # Never silently skip the separate point compiler and activation tests.
    return ("test-vector.py", "test-curve-abstraction.py")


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
        tests = mock_scripts(args.source.read_text(), args.curve_abi)
    except ValueError as exc:
        parser.error(str(exc))

    print(f"Curve ABI: {args.curve_abi}; selected {', '.join(tests)}", flush=True)
    if args.check_only:
        return

    for test in tests:
        print(f"Running {test}", flush=True)
        cmd = [sys.executable, str(pathlib.Path(__file__).with_name(test)),
               str(args.source), "--cc", args.cc]
        if args.sanitize:
            cmd.append("--sanitize")
        result = subprocess.run(cmd)
        if result.returncode:
            raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
