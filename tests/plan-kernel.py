#!/usr/bin/env python3
"""Resolve an explicit test request into bounded GitHub Actions matrices."""
import argparse
import json
import os
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
SUITES = ("smoke", "legacy-clang", "trim", "baseline", "extended", "all")
REPOS = ("TsunamiMommy/it87", "frankcrawford/it87")
CURVE_ABIS = ("base", "vectors", "coordinates")


def plan(request, matrix):
    repo = request.get("driver_repo")
    sha = request.get("driver_sha", "")
    suite = request.get("suite")
    seed = request.get("seed", 1)
    # Historical requests always ran the vector tests; preserve that default.
    curve_abi = request.get("curve_abi", "vectors")
    if repo not in REPOS or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Use an allowed it87 repository and a full lowercase commit SHA")
    if suite not in SUITES or type(seed) is not int or not 0 <= seed <= 2**31 - 10:
        raise ValueError("Invalid suite or random seed")
    if curve_abi not in CURVE_ABIS:
        raise ValueError("Curve ABI must be base, vectors or coordinates")
    jobs = []

    def add(tag, cc, profile="standard", rng_seed=0):
        if tag not in matrix["baseline_tags"] or cc not in ("gcc", "clang"):
            raise ValueError("Invalid kernel target")
        settings = matrix["profiles"][profile]
        if settings.get("compiler", cc) != cc:
            raise ValueError("Profile requires a different compiler")
        name = f"{tag}-{cc}-{profile}" + (f"-{rng_seed}" if settings.get("random") else "")
        jobs.append({"tag": tag, "cc": cc, "profile": profile, "seed": rng_seed, "name": name})

    if suite == "smoke":
        for tag in matrix["smoke_tags"]:
            add(tag, "gcc")
    if suite == "legacy-clang":
        for tag in matrix["legacy_clang_config"]:
            add(tag, "clang")
    if suite in ("baseline", "all"):
        for tag in matrix["baseline_tags"]:
            for cc in ("gcc", "clang"):
                add(tag, cc)
    if suite in ("extended", "all"):
        for tag in matrix["expanded_tags"]:
            for profile in matrix["expanded_profiles"]:
                add(tag, "gcc", profile)
    if suite in ("trim", "extended", "all"):
        for tag in matrix["trim_tags"]:
            for profile in ("trim-count", "trim-both"):
                add(tag, "gcc", profile)
    if suite in ("extended", "all"):
        for tag in matrix["special_tags"]:
            add(tag, "clang", "clang-lto")
            add(tag, "gcc", "preempt-rt")
        for tag in matrix["random_tags"]:
            for i in range(matrix["random_count_per_tag"]):
                add(tag, "gcc", "randconfig", seed + i)
    distros = matrix["distros"][:1] if suite in ("smoke", "legacy-clang", "trim") else matrix["distros"]
    if len({job["name"] for job in jobs}) != len(jobs) or not 1 <= len(jobs) <= 250:
        raise ValueError("Duplicate or oversized matrix")
    return {"driver_repo": repo, "driver_sha": sha, "suite": suite,
            "curve_abi": curve_abi,
            "source_matrix": {"include": jobs}, "distro_matrix": {"include": distros}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=pathlib.Path, default=HERE / "kernel-request.json")
    parser.add_argument("--matrix", type=pathlib.Path, default=HERE / "kernel-matrix.json")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args()
    result = plan(json.loads(args.request.read_text()), json.loads(args.matrix.read_text()))
    print(json.dumps(result, indent=2))
    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            for k, v in result.items():
                f.write(f"{k}={json.dumps(v, separators=(',', ':')) if isinstance(v,dict) else v}\n")


if __name__ == "__main__":
    main()
