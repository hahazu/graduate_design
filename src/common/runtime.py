"""运行目录管理。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .constants import ARTIFACT_FILES, REPORT_FILES, STATE_FILES


class RuntimeLayout:
    """封装运行目录的固定布局。"""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.runs_dir = project_root / "runs"

    def create_run_dir(self, module_name: str) -> Path:
        """创建带时间戳的运行目录。"""

        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe_module_name = module_name.strip().replace(" ", "_").lower()
        run_id = f"{timestamp}-{safe_module_name}"
        run_dir = self.runs_dir / run_id
        (run_dir / "input").mkdir(parents=True, exist_ok=False)
        (run_dir / "state").mkdir(parents=True, exist_ok=False)
        (run_dir / "artifacts").mkdir(parents=True, exist_ok=False)
        (run_dir / "reports").mkdir(parents=True, exist_ok=False)
        return run_dir

    @staticmethod
    def required_paths(run_dir: Path) -> dict[str, list[Path]]:
        """返回运行目录下的必备文件路径。"""

        return {
            "state": [run_dir / "state" / name for name in STATE_FILES],
            "artifacts": [run_dir / "artifacts" / name for name in ARTIFACT_FILES],
            "reports": [run_dir / "reports" / name for name in REPORT_FILES],
        }


def resolve_run_dir(project_root: Path, run_id: str | None, run_path: str | None) -> Path:
    """根据 run_id 或路径定位运行目录。"""

    if run_path:
        return Path(run_path).resolve()
    if not run_id:
        raise ValueError("必须提供 run_id 或 run_path。")
    return (project_root / "runs" / run_id).resolve()
