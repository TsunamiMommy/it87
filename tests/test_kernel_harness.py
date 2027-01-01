"""Tests for the fork-only QA infrastructure, without a network or kernel build."""
import json
import pathlib
import runpy
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
planner = runpy.run_path(str(HERE / "plan-kernel.py"))
kernel = runpy.run_path(str(HERE / "test-kernel.py"))
mock = runpy.run_path(str(HERE / "test-mock.py"))
MATRIX = json.loads((HERE / "kernel-matrix.json").read_text())
REQUEST = json.loads((HERE / "kernel-request.json").read_text())


class HarnessTests(unittest.TestCase):
    def test_matrix_counts_and_unique_jobs(self):
        for suite, expected in [("smoke", 3), ("legacy-clang", 2), ("baseline", 52), ("extended", 93), ("all", 145)]:
            out = planner["plan"](dict(REQUEST, suite=suite), MATRIX)
            jobs = out["source_matrix"]["include"]
            self.assertEqual(len(jobs), expected)
            self.assertEqual(len({j["name"] for j in jobs}), expected)
            self.assertLess(len(jobs), 256)

    def test_curve_abi_request(self):
        plan = planner["plan"]
        for abi in ("base", "vectors"):
            self.assertEqual(plan(dict(REQUEST, curve_abi=abi), MATRIX)["curve_abi"], abi)
        old = dict(REQUEST)
        old.pop("curve_abi", None)
        self.assertEqual(plan(old, MATRIX)["curve_abi"], "vectors")
        for invalid in ("auto", "unknown", "", None, True):
            with self.assertRaisesRegex(ValueError, "Curve ABI"):
                plan(dict(REQUEST, curve_abi=invalid), MATRIX)

    def test_mock_contract(self):
        select = mock["mock_script"]
        base = "static u16 it87_h2ram_vector_base(void);"
        vectors = "\n".join(mock["VECTOR_MARKERS"])
        self.assertEqual(select(base, "base"), "test-pwm.py")
        self.assertEqual(select(vectors, "vectors"), "test-vector.py")
        with self.assertRaisesRegex(ValueError, "Expected expanded"):
            select(base, "vectors")
        for marker in mock["VECTOR_MARKERS"]:
            with self.assertRaisesRegex(ValueError, "Expected base"):
                select(base + "\n" + marker, "base")
            # Partial implementations must still attempt the full test.
            self.assertEqual(select(marker, "vectors"), "test-vector.py")
        with self.assertRaises(ValueError):
            select(base, "auto")

    def test_all_minor_tags_and_compilers(self):
        jobs = planner["plan"](dict(REQUEST, suite="baseline"), MATRIX)["source_matrix"]["include"]
        tags = {j["tag"] for j in jobs}
        self.assertEqual(tags, set(MATRIX["baseline_tags"]))
        for tag in tags:
            self.assertEqual({j["cc"] for j in jobs if j["tag"] == tag}, {"gcc", "clang"})

    def test_legacy_clang_suite(self):
        jobs = planner["plan"](dict(REQUEST, suite="legacy-clang"), MATRIX)["source_matrix"]["include"]
        self.assertEqual({(j["tag"], j["cc"], j["profile"]) for j in jobs},
                         {("v6.0", "clang", "standard"), ("v6.1", "clang", "standard")})

    def test_legacy_clang_kernel_config(self):
        get = kernel["source_config"]
        for tag in ("v6.0", "v6.1"):
            config, expected = get(tag, "clang", "standard")
            for name in ("CPU_SUP_INTEL", "CRYPTO", "CRYPTO_SHA256", "X86_SGX"):
                self.assertEqual(config[name], "y")
                self.assertEqual(expected[name], "y")
            if tag == "v6.1":
                for name in ("HYPERVISOR_GUEST", "X86_X2APIC"):
                    self.assertEqual(config[name], "y")
                    self.assertEqual(expected[name], "y")
            else:
                self.assertNotIn("X86_X2APIC", config)
            config, expected = get(tag, "gcc", "standard")
            self.assertNotIn("X86_SGX", config)
            self.assertNotIn("X86_SGX", expected)
        for tag, profile in (("v6.2", "standard"), ("v6.1", "x86-32")):
            config, expected = get(tag, "clang", profile)
            self.assertNotIn("X86_SGX", config)
            self.assertNotIn("X86_SGX", expected)
        config, expected = get("v6.1", "clang", "no-acpi-no-sleep")
        self.assertEqual(config["ACPI"], "n")
        self.assertEqual(expected["PM_SLEEP"], "n")
        self.assertEqual(expected["X86_SGX"], "y")
        self.assertNotIn("X86_SGX", MATRIX["base_config"])

    def test_legacy_clang_requires_sgx(self):
        config, expected = kernel["source_config"]("v6.1", "clang", "standard")
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d)/".config"
            p.write_text("".join(f"CONFIG_{k}={v}\n" for k, v in expected.items()))
            kernel["validate_config"](p, expected)
            p.write_text(p.read_text().replace("CONFIG_X86_SGX=y", "# CONFIG_X86_SGX is not set"))
            with self.assertRaisesRegex(RuntimeError, "X86_SGX"):
                kernel["validate_config"](p, expected)

    def test_reject_untrusted_repo_and_invalid_sha(self):
        for changes in [{"driver_repo":"somebody/other"}, {"driver_sha":"master"},
                        {"suite":"unknown"}, {"seed":-1}, {"seed":True}]:
            with self.assertRaises(ValueError):
                planner["plan"](dict(REQUEST, **changes), MATRIX)

    def test_config_parse_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d)/".config"
            p.write_text("CONFIG_MODULES=y\n# CONFIG_ACPI is not set\nCONFIG_HWMON=m\n")
            self.assertEqual(kernel["config_values"](p), {"MODULES":"y", "ACPI":"n", "HWMON":"m"})
            kernel["validate_config"](p, {"HWMON":"m","ACPI":"n","NO_SUCH_SYMBOL":"n"})
            with self.assertRaises(RuntimeError):
                kernel["validate_config"](p, {"ACPI":"y"})
            with self.assertRaises(RuntimeError):
                kernel["validate_config"](p, {"HWMON":"y"})

    def test_real_table_required(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d)/"Module.symvers"
            with self.assertRaises(RuntimeError):
                kernel["symbol_table"](p)
            p.write_text("")
            with self.assertRaises(RuntimeError):
                kernel["symbol_table"](p)
            p.write_text("0x1234\tacpi_check_address_range\tvmlinux\tEXPORT_SYMBOL\n")
            self.assertIn("acpi_check_address_range",kernel["symbol_table"](p))

    def test_trim_whitelist(self):
        symbols = {k:"" for k in ["acpi_check_address_range","acpi_resources_are_enforced","foo","bar"]}
        imports = {"acpi_check_address_range", "foo", "absent"}
        self.assertEqual(kernel["trim_whitelist"](symbols, imports, "count"),
                         ["acpi_resources_are_enforced","foo"])
        self.assertEqual(kernel["trim_whitelist"](symbols, imports, "both"),["foo"])

    def test_random_seed_reproducible(self):
        a = planner["plan"](dict(REQUEST,suite="extended",seed=42),MATRIX)
        b = planner["plan"](dict(REQUEST,suite="extended",seed=42),MATRIX)
        self.assertEqual(a,b)
        jobs = [j for j in a["source_matrix"]["include"] if j["profile"] == "randconfig"]
        self.assertEqual({j["seed"] for j in jobs},{42,43,44})


if __name__ == "__main__":
    unittest.main()
