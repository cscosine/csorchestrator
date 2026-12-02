# migration

The material for the move of the projects from csorchestrator 0.1.x to 1.0 (the new core; plan:
`cscosine/.github/plans/PLAN-csorchestrator-architecture.md`). Delete this folder when every project is on 1.0.

## reference/

What each project asks of csorchestrator 0.1.x: its project script, its config and its generated workflow, copied
verbatim from its `main` (plus the local `utils/` package of csqt6 and csopencvcuda, imported by their scripts). 1.0
must offer every feature these files use; its outputs may differ. Not linted (`reference/ruff.toml`), not run.

| Project | Commit of `main` | Date |
|---|---|---|
| third_party_base_libs | `28cde31` | 2026-12-01 |
| csqt6 | `0113ae5` | 2026-12-01 |
| csopencvcpu | `da492dd` | 2026-12-01 |
| csopencvcuda | `7403361` | 2026-12-02 |
| csfoundation | `8ad8532` | 2026-12-02 |
| csoptimization | `4b75abc` | 2026-12-02 |
| csImgTracker | `142f85c` | 2026-12-02 |
| csSkiTracker | `c191bf7` | 2026-12-02 |

To refresh one (after a change of its recipe), from the workspace with the project cloned next to csorchestrator:

```bash
p=csfoundation
git -C ../$p fetch origin main
for f in ${p}_project.py ${p}_config.py; do git -C ../$p show origin/main:$f > migration/reference/$p/$f; done
git -C ../$p show origin/main:.github/workflows/$p.yml > migration/reference/$p/$p.yml
```
