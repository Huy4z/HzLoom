"""Domain exception types for ProjectStore operations and concurrency conflicts."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from hzloom.project_models import SongProject

AssetKind = Literal["audio", "cover", "background", "effective_background"]


class AssetNotFoundError(LookupError):
    """Raised when a requested project asset or analysis artifact does not exist."""


class ProjectStoreError(Exception):
    """Base error raised by ProjectStore implementations."""


class ProjectNotFoundError(ProjectStoreError):
    """Raised when a requested project_id does not exist in storage."""


class ProjectAlreadyExistsError(ProjectStoreError):
    """Raised when creating a project whose project_id already exists."""


class InvalidProjectPathError(ProjectStoreError):
    """Raised when a project_id or asset relative path escapes storage isolation."""


class AssetInUseError(ProjectStoreError):
    """Raised when attempting to overwrite or remove an asset file currently in use."""


class ProjectInUseError(ProjectStoreError):
    """Raised when deleting or modifying a project blocked by active tasks or sessions."""

    def __init__(self, project_id: str, reasons: list[str] | tuple[str, ...]) -> None:
        self.project_id = project_id
        deduped = list(dict.fromkeys(r for r in reasons if r))
        self.reasons = deduped
        reason_text = "、".join(deduped) if deduped else "存在活动任务"
        super().__init__(
            f"工程正被使用（{reason_text}），请等待相关任务结束或取消并确认退出后再操作。"
        )


class ProjectEditConflictError(ProjectStoreError):
    """Raised when an optimistic project edit targets a stale edit_version."""

    def __init__(self, expected_edit_version: int, current_project: SongProject) -> None:
        self.expected_edit_version = expected_edit_version
        self.current_project = current_project
        super().__init__(
            f"工程已在别处修改（当前编辑版本 {current_project.edit_version}，"
            f"提交基于版本 {expected_edit_version}），已保留你的草稿。"
        )


class NotesEditConflictError(ProjectStoreError):
    """Raised when an optimistic PublishingNotes save targets a stale notes_version."""

    def __init__(
        self,
        expected_notes_version: int,
        current_notes_version: int,
        current_content: str,
        notes_relpath: str,
        updated_at: datetime | None,
    ) -> None:
        self.expected_notes_version = expected_notes_version
        self.current_notes_version = current_notes_version
        self.current_content = current_content
        self.notes_relpath = notes_relpath
        self.updated_at = updated_at
        super().__init__(
            f"宣发灵感笔记已在别处修改（当前版本 {current_notes_version}，"
            f"提交基于版本 {expected_notes_version}），已保留你的草稿。"
        )
