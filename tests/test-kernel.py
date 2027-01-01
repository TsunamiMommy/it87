#!/usr/bin/env python3
"""Build it87 against real kernel headers/symbol tables, without loading it.

Source mode builds a minimal complete kernel before building the external
module. Headers mode uses a distro/developer-provided configured build tree.
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
MATRIX = json.loads((HERE / "kernel-matrix.json").read_text())
OPTIONAL = {"acpi_check_address_range", "acpi_resources_are_enforced"}


def config_values(path):
    values = {}
    for line in path.read_text().splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            values[key[7:]] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            values[line[9:-11]] = "n"
    return values


def validate_config(path, expected):
    values = config_values(path)
    wrong = {k: (v, values.get(k, "n")) for k, v in expected.items()
             if values.get(k, "n") != v}
    if wrong:
        raise RuntimeError(f"Kconfig did not realize requested profile (expected, actual): {wrong}")


def source_config(tag, compiler, profile, matrix=MATRIX):
    """Return the config fragment and the effective settings to verify."""
    settings = matrix["profiles"][profile]
    arch = settings.get("arch", "x86_64")
    config = dict(matrix["base_config"], **settings["config"])
    expected = dict(matrix["base_expected"], **settings["expected"])
    config["64BIT"] = "n" if arch == "i386" else "y"
    expected["64BIT"] = config["64BIT"]

    # Linux 6.0/6.1 unconditionally version the SGX entry in their x86-64
    # vDSO linker script. Modern LLD rejects it if SGX is not built.
    # Enable its real Kconfig dependencies only on the affected builds.
    # No kernel source edits or undefined-version linker flags.
    if compiler == "clang" and arch == "x86_64":
        legacy = matrix["legacy_clang_config"].get(tag, {})
        config.update(legacy)
        expected.update(legacy)
    return config, expected


def symbol_table(path):
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError(f"Missing/empty real kernel symbol table: {path}")
    result = {}
    for line in path.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 4:
            result[fields[1]] = line
    if not result:
        raise RuntimeError(f"Invalid kernel symbol table: {path}")
    return result


def trim_required_absent(variant):
    if variant == "count":
        return {"acpi_check_address_range"}
    if variant == "both":
        return set(OPTIONAL)
    raise ValueError("unknown trim variant")


def trim_whitelist(symbols, imported, variant):
    exclude = trim_required_absent(variant)
    # CONFIG_MODVERSIONS makes modpost add module_layout as an implicit
    # dependency. It is not an undefined ELF symbol reported by nm -u.
    # Keep it if the normal kernel exports it, without fabricating exports.
    keep = ((set(imported) | {"module_layout"}) & set(symbols)) - exclude
    if variant == "count" and "acpi_resources_are_enforced" in symbols:
        keep.add("acpi_resources_are_enforced")
    return sorted(keep)


def validate_trim_exports(trimmed, required, variant):
    retained = trim_required_absent(variant) & set(trimmed)
    if retained:
        raise RuntimeError("Trim scenario not realized: optional exports remain: "
                           + ", ".join(sorted(retained)))
    missing = set(required) - set(trimmed)
    if missing:
        raise RuntimeError("Trim scenario lost required kernel exports: "
                           + ", ".join(sorted(missing)))


def select_headers():
    roots = [pathlib.Path("/usr/src"), pathlib.Path("/lib/modules")]
    candidates = set()
    for root in roots:
        if not root.exists():
            continue
        for entry in root.glob("*/Module.symvers"):
            candidates.add(entry.parent.resolve())
        for entry in root.glob("*/*/Module.symvers"):
            candidates.add(entry.parent.resolve())
    candidates = [p for p in candidates if (p/"Makefile").is_file()]
    if not candidates:
        raise RuntimeError("No configured kernel headers with Module.symvers found; supply --headers")
    def version_key(p):
        return tuple((0, int(x)) if x.isdigit() else (1, x)
                     for x in re.split(r"(\d+)", p.name))
    return sorted(candidates, key=version_key)[-1]


class Runner:
    def __init__(self, logs, jobs):
        self.logs = logs.resolve()
        self.logs.mkdir(parents=True, exist_ok=True)
        self.jobs = jobs
        self.stage = "setup"
        self.env = os.environ.copy()
        for key in ("KBUILD_MODPOST_WARN", "KBUILD_MODPOST_NOFINAL", "KBUILD_EXTRA_SYMBOLS"):
            self.env.pop(key, None)
        self.report = {"status": "failed", "stage": self.stage}

    def run(self, stage, cmd, extra_env=None, capture=False):
        self.stage = stage
        self.report["stage"] = stage
        print(f"=== {stage}: {' '.join(map(str, cmd))}", flush=True)
        env = dict(self.env, **(extra_env or {}))
        log = self.logs / f"{stage}.log"
        with log.open("w") as out:
            p = subprocess.run(list(map(str, cmd)), env=env, stdout=out, stderr=subprocess.STDOUT)
        if p.returncode:
            print("\n".join(log.read_text(errors="replace").splitlines()[-100:]), file=sys.stderr)
            raise RuntimeError(f"{stage} failed ({p.returncode}), see {log.name}")
        if capture:
            return log.read_text().strip()

    def record_kernel(self, build, label):
        table = build / "Module.symvers"
        symbols = symbol_table(table)
        shutil.copyfile(table, self.logs / f"{label}.Module.symvers")
        config = build / ".config"
        if config.is_file():
            shutil.copyfile(config, self.logs / f"{label}.config")
        optional = {k: k in symbols for k in sorted(OPTIONAL)}
        self.report[label] = {"build_tree": str(build), "export_count": len(symbols),
                              "optional_acpi_exports": optional,
                              "symvers_sha256": hashlib.sha256(table.read_bytes()).hexdigest()}
        print(f"{label}: {len(symbols)} exports, optional ACPI exports: {optional}", flush=True)
        return symbols

    def module(self, make, driver, label):
        self.run(label+"-clean", make + [f"M={driver}", "clean"])
        self.run(label+"-module", make + [f"M={driver}", "W=1", f"-j{self.jobs}", "modules"])
        ko = driver / "it87.ko"
        if not ko.is_file() or not ko.stat().st_size:
            raise RuntimeError("Kbuild reported success without producing it87.ko")
        undefined = self.run(label+"-imports", ["nm", "-u", ko], capture=True)
        self.run(label+"-modinfo", ["modinfo", ko], capture=True)
        self.report[label]["module_sha256"] = hashlib.sha256(ko.read_bytes()).hexdigest()
        return {line.split()[-1] for line in undefined.splitlines() if line.split()}

    def source(self, args, driver):
        profile = MATRIX["profiles"][args.profile]
        if args.tag not in MATRIX["baseline_tags"] or profile.get("compiler", args.cc) != args.cc:
            raise ValueError("unsupported tag or compiler")
        work = args.work.resolve()
        src, build = work / "linux", work / "out"
        work.mkdir(parents=True, exist_ok=True)
        if src.exists() or build.exists():
            raise RuntimeError("Use a fresh --work directory; refusing to mix kernel builds")
        # Mainline minor release tags are in torvalds/linux; patch releases in stable.
        repo = "gregkh/linux" if re.fullmatch(r"v\d+\.\d+\.\d+", args.tag) else "torvalds/linux"
        self.run("kernel-clone", ["git", "clone", "--depth", "1", "--single-branch",
                                  "--branch", args.tag, f"https://github.com/{repo}.git", src])
        self.report["kernel_commit"] = self.run("kernel-revision", ["git", "-C", src, "rev-parse", "HEAD"], capture=True)
        build.mkdir()
        arch = profile.get("arch", "x86_64")
        compiler = args.cc
        cc_command = f"ccache {compiler}" if shutil.which("ccache") else compiler
        make = ["make", "-C", str(src), f"O={build}", f"ARCH={arch}", f"CC={cc_command}"]
        if compiler == "clang":
            make += ["LLVM=1"]
        self.run("compiler-version", [compiler, "--version"])
        fragment = work / "required.config"
        config, expected = source_config(args.tag, compiler, args.profile)
        fragment.write_text("".join(f"CONFIG_{k}={v}\n" if v != "n" else
                                    f"# CONFIG_{k} is not set\n" for k, v in config.items()))
        shutil.copyfile(fragment, self.logs / "required.config")
        random = profile.get("random", False)
        self.run("kernel-config", make + ["randconfig" if random else "allnoconfig"],
                 {"KCONFIG_ALLCONFIG": str(fragment), **({"KCONFIG_SEED": str(args.seed),
                  "KCONFIG_PROBABILITY": "8:5:5"} if random else {})})
        self.stage = "kernel-config-validation"
        self.report["stage"] = self.stage
        shutil.copyfile(build/".config", self.logs/"generated.config")
        validate_config(build/".config", expected)
        # A prepared tree is NOT enough: produce the genuine linked export table.
        self.run("kernel-build", make + [f"-j{self.jobs}", "vmlinux", "modules"])
        symbols = self.record_kernel(build, "normal")
        imports = self.module(make, driver, "normal")
        if profile.get("trim"):
            variant = profile["trim"]
            self.stage = "trim-fixture"
            self.report["stage"] = self.stage
            if not OPTIONAL <= set(symbols):
                raise RuntimeError("Normal configuration must export both optional ACPI symbols for the trim fixture")
            required = trim_whitelist(symbols, imports, variant)
            whitelist = work / "required-exports.txt"
            whitelist.write_text("\n".join(required) + "\n")
            shutil.copyfile(whitelist, self.logs / "required-exports.txt")
            self.run("trim-config", [src/"scripts/config", "--file", build/".config",
                                    "--enable", "TRIM_UNUSED_KSYMS",
                                    "--set-str", "UNUSED_KSYMS_WHITELIST", whitelist])
            self.run("trim-olddefconfig", make + ["olddefconfig"])
            validate_config(build/".config", dict(expected, TRIM_UNUSED_KSYMS="y"))
            self.run("trim-kernel-build", make + [f"-j{self.jobs}", "vmlinux", "modules"])
            trimmed = self.record_kernel(build, "trimmed")
            self.stage = "trim-fixture-validation"
            self.report["stage"] = self.stage
            validate_trim_exports(trimmed, required, variant)
            self.module(make, driver, "trimmed")

    def headers(self, args, driver):
        build = args.headers.resolve() if args.headers else select_headers()
        if not (build/"Makefile").is_file():
            raise RuntimeError(f"Missing kernel build Makefile: {build}")
        self.run("compiler-version", [args.cc, "--version"])
        release = self.run("kernel-release", ["make", "-s", "-C", build, "kernelrelease"], capture=True)
        self.report["kernel_release"] = release
        self.record_kernel(build, "normal")
        make = ["make", "-C", str(build), f"CC={args.cc}"]
        if args.cc == "clang":
            make += ["LLVM=1"]
        self.module(make, driver, "normal")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("source", "headers"))
    parser.add_argument("--driver", type=pathlib.Path, required=True)
    parser.add_argument("--logs", type=pathlib.Path, required=True)
    parser.add_argument("--work", type=pathlib.Path)
    parser.add_argument("--headers", type=pathlib.Path)
    parser.add_argument("--tag")
    parser.add_argument("--profile", choices=list(MATRIX["profiles"]), default="standard")
    parser.add_argument("--cc", choices=("gcc", "clang"), default="gcc")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=min(os.cpu_count() or 2, 4))
    args = parser.parse_args()
    if args.jobs < 1 or (args.mode == "source" and (not args.tag or not args.work)):
        parser.error("source mode requires --tag and --work; --jobs must be positive")
    runner = Runner(args.logs, args.jobs)
    driver = args.driver.resolve()
    try:
        if not (driver/"it87.c").is_file() or not (driver/"Makefile").is_file():
            raise RuntimeError("Supplied --driver is not an it87 source directory")
        runner.report.update(mode=args.mode, tag=args.tag, profile=args.profile,
                             compiler=args.cc, seed=args.seed)
        runner.report["driver_commit"] = runner.run("driver-revision", ["git", "-C", driver, "rev-parse", "HEAD"], capture=True)
        getattr(runner, args.mode)(args, driver)
        runner.report.update(status="passed", stage="complete")
    except (OSError, RuntimeError, ValueError) as exc:
        runner.report["error"] = str(exc)
        print(f"ERROR: {exc}", file=sys.stderr)
    finally:
        (runner.logs / "result.json").write_text(json.dumps(runner.report, indent=2) + "\n")
    return 0 if runner.report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
