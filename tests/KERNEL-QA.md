# Fork-only kernel interface QA

This infrastructure is maintained on **qa/kernel-interface in
TsunamiMommy/it87**. Do not merge or cherry-pick the QA commits into
master, development branches, or upstream pull requests. The test workflow
checks out the driver and the QA suite into separate directories. It accepts
only an exact 40-character commit SHA in TsunamiMommy/it87 or
frankcrawford/it87; it cannot silently test a moved branch tip.

## Queue a run from any development branch

Make sure the development commit is pushed to your fork first.
Uncommitted changes are not included. From the it87 repository:

```sh
git fetch origin qa/kernel-interface
git show origin/qa/kernel-interface:tests/queue-kernel-qa.sh | bash -s -- fixes smoke base
```

To test a different already-pushed branch or an exact commit:

```sh
git show origin/qa/kernel-interface:tests/queue-kernel-qa.sh | bash -s -- fan-curve-control baseline coordinates
git show origin/qa/kernel-interface:tests/queue-kernel-qa.sh | bash -s -- fixes extended base 314159
```

The argument order is ref, suite, curve ABI, optional seed. Choose
the expected interface deliberately:

- `base`: pre-expanded-curve ABI (including fixes based on the
  vector-control revert). Run the complete PWM regression.
- `vectors`: the original expanded vector ABI, without staged coordinates.
  Run the PWM regression and the raw vector/sysfs regression.
- `coordinates`: staged automatic curve programming and the point editor,
  as on `fan-curve-control`. Run all PWM, raw vector and coordinate
  regressions, including draft readback, source masks, point compilation
  and activation/recovery.

The request records this choice alongside the immutable driver SHA.
The queue helper and CI planner verify the expected ABI before
scheduling kernel builds. Base requests reject expanded curve markers.
Vector-only requests reject coordinate markers, and coordinate
requests require both sets of markers. The mock runner repeats
these checks and never falls back to an older suite after a failed
test. Tests for a changed curve ABI must be updated explicitly rather
than skipped.
Historical requests and commands that omit the ABI retain the vectors
requirement; a numeric third argument still selects the old seed syntax.

The helper verifies both origin URLs, validates the commit and request,
creates a temporary detached QA worktree, commits only the request JSON
(or an empty repeat request), and fast-forwards **only**
refs/heads/qa/kernel-interface. Your current branch and working tree
remain unchanged. It refuses QA-bearing driver targets and never
pushes a development branch or uses a force push. A concurrent request
may require retrying after the QA branch advances.

Find results at <https://github.com/TsunamiMommy/it87/actions>.
With the GitHub CLI:

```sh
gh run list -R TsunamiMommy/it87 --branch qa/kernel-interface --workflow kernel-regression.yml
gh run watch -R TsunamiMommy/it87
```

The branch-specific push trigger avoids putting workflow files into the
default branch. GitHub Actions schedules and normal workflow_dispatch
are default-branch-dependent; this branch deliberately does not claim
native scheduled or manual dispatch support. Any external scheduler can
run the same queue helper using your existing Git authentication, if
you want recurring testing later. No PAT or secret is needed inside CI.

If Actions is disabled on the fork, open its Actions tab and enable
workflows there. When queuing via GitHub CLI or normal git push, do not
use an Actions workflow's own GITHUB_TOKEN to push the request: pushes
using that token generally do not trigger further workflow runs.

## Suites

| Suite | Complete kernel builds (jobs) | Distro header jobs | Mock jobs |
| --- | ---: | ---: | ---: |
| smoke | 3 | 1 | 2 |
| legacy-clang | 2 | 1 | 2 |
| trim | 8 | 1 | 2 |
| baseline | 52 | 3 | 2 |
| extended | 93 | 3 | 2 |
| all | 145 | 3 | 2 |

A trimmed-symbol job builds a normal kernel and module, derives the
required-import whitelist, then rebuilds the kernel with the optional
ACPI exports trimmed and runs modpost again. Therefore some jobs do
more than one full kernel build. The matrix is deliberately bounded;
source jobs run with max-parallel 4 and a 90-minute timeout per job.
Start with smoke; the larger suites are opt-in and can consume substantial
CI time and storage.

- Smoke: v6.0, exact v6.10.11, v7.3 (GCC), Ubuntu headers.
- Legacy-clang: v6.0 and v6.1 (Clang), plus Ubuntu headers and mocks.
  Use this suite to verify the old LLVM fixture without a full baseline run.
- Trim: v6.0, v6.10.11, v6.12 and v7.3 with both trimmed-export
  profiles (GCC), Ubuntu headers and mocks. Use this focused suite to
  verify the optional ACPI export fixtures before running the full matrix.
- Baseline: v6.0 through v6.19, v6.10.11, and v7.0 through v7.4,
  each using GCC and Clang; Ubuntu, Debian stable, and Fedora headers.
- Extended: selected versions including API transition boundaries,
  ACPI and PM sleep on/off, hwmon and VID built-in/module/absent,
  no modversions, PCI/DMI off, x86-32, two trimmed-export profiles,
  reproducible randconfig, Clang ThinLTO and PREEMPT_RT.
- All: union of baseline and extended.

Every source profile uses real Kconfig dependency resolution and asserts
the final expected configuration before compiling. The in-tree it87
is disabled; the Winbond driver selects HWMON_VID where required.
The non-boot-oriented small kernel uses `allnoconfig` and an explicit seed
fragment, or a constrained `randconfig`. Kernel build failures and
unrealized config fixtures are reported separately from module failures.
Some experimental profiles may expose preexisting unsupported configurations.
Do not report them as passing unless the requested configuration was
actually realized and the external module linked.

The x86-64 Clang fixtures for v6.0 and v6.1 explicitly enable SGX and
its crypto dependencies. v6.1 additionally enables guest support and
x2APIC to satisfy its SGX dependencies. Those kernels unconditionally
list the SGX entry point in their vDSO linker script, which modern LLD
rejects when SGX is disabled (fixed in v6.2). All requested settings
are verified after Kconfig resolution. GCC, newer kernels and 32-bit
profiles are unchanged; the kernel sources and linker validation are
also unchanged. No SGX hardware is required to compile the kernel.

The trimmed-export tests use an actual full kernel rebuild, not an
edited Module.symvers. All normal module imports (except the selected
optional ACPI exports) are whitelisted when possible. The whitelist also
retains `module_layout` if exported by the normal kernel: modpost adds
this implicit module-versioning dependency, so it is absent from
`nm -u`. The resulting symbol table must really omit the requested
optional exports and retain every whitelisted export. Missing required
exports are reported as an invalid trim fixture before module linking. An unpatched driver
may fail modpost; that's a legitimate module-interface regression.
If in-tree modules keep an optional symbol despite the fixture, the
test fails as an unrealized fixture rather than reporting false coverage.

The distro containers install header packages for their own distribution,
not the host runner's `uname -r`. Ubuntu 24.04 is pinned by release;
Debian stable and Fedora latest intentionally move with their respective
distributions. Each run records its actual kernel release/configuration.
Locally installed XanMod, CachyOS, Nobara, and custom kernel
header packages can be tested using the local headers mode below; there
are no automatic download/install steps for those third-party kernels.

## Local compile-only checks

In a separate worktree containing QA, test a clean driver worktree using
an already installed build tree. This calls Kbuild clean and modules in
the supplied driver directory; use a disposable driver worktree rather
than a live build directory with artifacts you need.

```sh
git worktree add --detach ../it87-kernel-qa origin/qa/kernel-interface
git worktree add --detach ../it87-driver-test HEAD
python3 ../it87-kernel-qa/tests/test-kernel.py headers \
  --driver ../it87-driver-test --headers "/lib/modules/$(uname -r)/build" \
  --logs /tmp/it87-kernel-qa-logs
```

For multiple installed kernels, supply each actual build directory in
turn and a distinct log directory:

```sh
for b in /lib/modules/*/build; do
    test -s "$b/Module.symvers" || continue
    k="$(basename "$(dirname "$b")")"
    python3 ../it87-kernel-qa/tests/test-kernel.py headers \
        --driver ../it87-driver-test --headers "$b" \
        --logs "/tmp/it87-kernel-qa-logs/$k" || echo "FAILED: $k"
done
```

Use a complete header package or configured built kernel tree.
`modules_prepare` alone is not sufficient to create Module.symvers.
The source mode clones the selected tag into a fresh work directory;
it builds vmlinux and modules, then it87. For example:

```sh
python3 ../it87-kernel-qa/tests/test-kernel.py source \
  --driver ../it87-driver-test --tag v6.10.11 --profile trim-count \
  --cc gcc --work /tmp/it87-linux-61011 --logs /tmp/it87-61011-logs
```

Dependencies: git, Python 3, make, GCC or Clang/LLVM/LLD, bc, bison,
flex, libelf development headers, OpenSSL development headers, binutils,
kmod and kernel-specific build tools. ccache is optional and used for
source builds when available. Baseline CI uses a bounded compiler cache
on the persistent QA branch; actual kernel object trees and Module.symvers
are rebuilt, not synthesized.

## Local mock checks

Test the exact source with the same ABI contract as the CI request:

```sh
python3 ../it87-kernel-qa/tests/test-mock.py it87.c --curve-abi base --cc gcc --sanitize
python3 ../it87-kernel-qa/tests/test-mock.py it87.c --curve-abi vectors --cc clang --sanitize
python3 ../it87-kernel-qa/tests/test-mock.py it87.c --curve-abi coordinates --cc gcc --sanitize
python3 ../it87-kernel-qa/tests/test-mock.py it87.c --curve-abi coordinates --cc clang --sanitize
```

Choose the ABI appropriate to the revision; run both compilers for full
mock coverage.

## Validation and scope

Each build records driver/kernel revisions, compiler output, Kbuild logs,
actual .config, genuine Module.symvers, undefined module imports, modinfo,
SHA256 checksums and a JSON stage/result. GitHub Actions uploads these
logs even for a failed run if the logs were produced. All jobs are
read-only with respect to the hosted repository, except the user's
separate queue push. No CI job installs or loads an it87 module or
accesses host fan hardware.

Passing mock/compile tests is not proof of successful hardware probe,
safe fan control, lockdep correctness, system suspend/hibernate,
or module loading on a specific running kernel. Hardware and runtime
testing remain separate. Do not suppress modpost errors with
KBUILD_MODPOST_WARN.
