"""Map stable project IDs to local repositories and their controller state."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, TypedDict
from uuid import uuid4

from .controller import Controller
from .paths import ensure_inside
from .project_folders import ProjectFolders
from .state_store import JsonStore
from .worktrees import belongs_to_project, run_git


class Project(TypedDict):
    project_id: str
    repository: str
    legacy: bool


class ProjectRegistry:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self._store = JsonStore(
            self.root, "projects.json", "projects.lock", lambda: {"active_project_id": None, "projects": []}
        )

    def _read_registry(self) -> tuple[list[Project], str | None]:
        """Adopt a pre-existing single-project state in place on first use."""
        state = self._store.load()
        projects = state["projects"]
        active_id = state["active_project_id"]
        if not projects:
            legacy_state = Controller(self.root).load()
            legacy_repository = legacy_state.get("repository")
            if legacy_repository:
                for task in legacy_state["tasks"]:
                    worktree = task.get("worktree")
                    if worktree and not belongs_to_project(worktree, legacy_repository):
                        raise RuntimeError(
                            f"Cannot register existing state: {task['id']} belongs to a different worktree root."
                        )
                project = self._new_project(legacy_repository, legacy=True)
                active_id = project["project_id"]
                projects.append(project)
                self._save(projects, active_id)
        return projects, active_id

    def _save(self, projects: list[Project], active_id: str | None) -> None:
        self._store.save({"projects": projects, "active_project_id": active_id})

    @staticmethod
    def _new_project(repository: str, *, legacy: bool) -> Project:
        return {"project_id": f"p-{uuid4().hex}", "repository": repository, "legacy": legacy}

    @staticmethod
    def _find(projects: list[Project], project_id: str) -> Project:
        for project in projects:
            if project["project_id"] == project_id:
                return project
        raise KeyError(f"Unknown project: {project_id}")

    def _project_root(self, project: Project) -> Path:
        if project["legacy"]:
            return self.root
        return ensure_inside(self.root, "projects", project["project_id"])

    def _controller(self, project: Project) -> Controller:
        return Controller(
            self._project_root(project), project_id=project["project_id"], repository=project["repository"]
        )

    def list(self) -> tuple[list[Project], str | None]:
        with self._store.locked():
            return self._read_registry()

    def current(self) -> Controller:
        projects, active_id = self.list()
        if active_id is None:
            return Controller(self.root)
        return self._controller(self._find(projects, active_id))

    def get(self, project_id: str) -> Controller:
        projects, _ = self.list()
        return self._controller(self._find(projects, project_id))

    def get_approved(self, project_id: str, folders: ProjectFolders) -> Controller:
        project = self.get(project_id)
        repository = Path(project.load()["repository"])
        if not repository.is_relative_to(folders.root):
            raise ValueError("The registered project is outside ENV_WORKING_FOLDER.")
        relative = repository.relative_to(folders.root)
        folders.repository("" if relative == Path(".") else relative.as_posix())
        return project

    def select(self, project_id: str) -> Controller:
        with self._store.locked():
            projects, active_id = self._read_registry()
            selected = self._find(projects, project_id)
            if active_id != project_id:
                self._save(projects, project_id)
            return self._controller(selected)

    def attach(self, path: str | Path, *, select: bool = True) -> Controller:
        if not path:
            raise ValueError("Repository path is required.")
        repository = str(Path(run_git(Path(path).resolve(), ["rev-parse", "--show-toplevel"])).resolve())
        if not (Path(repository) / ".git").is_dir():
            raise ValueError("Register the main checkout of the repository, outside a linked Git worktree.")
        return self._attach(repository, Controller.attach_repository, select=select)

    def attach_approved(self, repository: Path) -> Controller:
        """Register a checkout already verified by the host folder picker."""
        return self._attach(str(repository), Controller.record_repository, select=False)

    def _attach(
        self, repository: str, initialize: Callable[[Controller, str], str], *, select: bool
    ) -> Controller:
        with self._store.locked():
            projects, active_id = self._read_registry()
            project = next((entry for entry in projects if entry["repository"] == repository), None)
            is_new = project is None
            if is_new:
                project = self._new_project(repository, legacy=not projects)
                initialize(Controller(self._project_root(project)), repository)
                projects.append(project)
            if select or active_id is None:
                active_id = project["project_id"]
            if is_new or select:
                self._save(projects, active_id)
            return self._controller(project)
