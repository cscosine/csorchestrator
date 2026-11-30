import os
import sys
from pathlib import Path
from typing import cast

from csorchestrator.portable.quality_checks import run_quality_checks

source_dir = cast(Path, "__SOURCE_DIR__")  # fmt: skip
name = "__NAME__"
variant = "__VARIANT__"
tools_dir = cast(Path, "__TOOLS_DIR__")  # fmt: skip
reports_dir = cast(Path, "__REPORTS_DIR__")  # fmt: skip

summary = os.environ.get("GITHUB_STEP_SUMMARY")
errors_list = run_quality_checks(
    source_dir=Path(source_dir),
    name=name,
    variant=variant,
    project_dir=Path.cwd(),
    tools_dir=Path(tools_dir),
    reports_dir=Path(reports_dir),
    summary_file=Path(summary) if summary else None,
)

if len(errors_list) > 0:
    for e in errors_list:
        print(e)
    sys.exit("ERROR: quality checks")
