# 0.5.0rc1 release gate

**Status: ready for a private development-repository import; not a production recovery release.**

| Gate | State |
|---|---|
| Unified command line, package metadata and installable wheel | Local build and smoke test |
| Synthetic metadata/journal tests and clone safety regressions | See TEST-RESULTS.txt |
| Compiler warnings treated as errors | Local gate |
| Python 3.8 syntax compatibility | Local AST check; runtime CI pending |
| e2fsck before and after recovery | Implemented, required by default; independent successful execution unavailable locally |
| Kernel-generated internal JBD2 journal fixture | CI script provided; not run locally |
| Actual reflink success | Not available locally; no implicit-copy fallback tested |
| Device-mapper COW / TB-scale recovery | Not implemented |
| Raw-device apply / resume / rollback | Deliberately unavailable |
| Public license and third-party distribution review | Pending owner decision |
| Privacy review | Only synthetic fixtures and generalized case notes included; no incident archives or credentials |

CI jobs are required before calling a recovery result independently validated. A passing CI run does not establish that a real disk or every ext4 feature is supported. If real-kernel or fsck tests fail, fix the implementation/fixture instead of disabling those checks. `--allow-no-fsck` must never be treated as a release gate waiver.

Before adding raw-device support: design verified offline identity, all-block preconditions, snapshot health checks, mounted/holder rejection, exact before/after journal, crash recovery, power-failure injection and an independent restore/rollback procedure. Test on disposable images, then isolated devices with complete backups. A delta archive alone is not authorization to apply anything.
