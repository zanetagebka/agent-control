"""Browse directories and recognize Git checkouts inside an approved host folder."""

import errno
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .worktrees import PROJECT_SANDBOX_DIR


_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_RESERVED_DIRECTORIES = {".git", PROJECT_SANDBOX_DIR}


class ProjectFolders:
    def __init__(self, path: str | Path) -> None:
        root = Path(path).expanduser()
        if not root.is_absolute():
            raise ValueError("ENV_WORKING_FOLDER must be an absolute path")
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("ENV_WORKING_FOLDER must be a directory")
        root_stat = self.root.stat()
        self._root_identity = (root_stat.st_dev, root_stat.st_ino)

    @contextmanager
    def _open(self, relative_path: str):
        segments = relative_path.split("/") if relative_path else []
        if any(segment in {"", ".", "..", *_RESERVED_DIRECTORIES} or "\x00" in segment for segment in segments):
            raise ValueError("Choose a folder inside ENV_WORKING_FOLDER")
        fd = os.open(self.root, _DIRECTORY_FLAGS)
        try:
            root_stat = os.fstat(fd)
            if (root_stat.st_dev, root_stat.st_ino) != self._root_identity:
                raise PermissionError("The approved folder has changed")
            for segment in segments:
                child = os.open(segment, _DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd, self.root.joinpath(*segments)
        finally:
            os.close(fd)

    @staticmethod
    def _is_checkout(directory: int) -> bool:
        try:
            git = os.open(".git", _DIRECTORY_FLAGS, dir_fd=directory)
        except OSError as error:
            if error.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
                return False
            raise
        try:
            head = os.stat("HEAD", dir_fd=git, follow_symlinks=False)
            objects = os.stat("objects", dir_fd=git, follow_symlinks=False)
            return stat.S_ISREG(head.st_mode) and stat.S_ISDIR(objects.st_mode)
        except FileNotFoundError:
            return False
        finally:
            os.close(git)

    def browse(self, relative_path: str) -> dict:
        with self._open(relative_path) as (directory, path):
            with os.scandir(directory) as entries:
                folders = sorted(
                    (entry.name for entry in entries
                     if entry.name not in _RESERVED_DIRECTORIES and entry.is_dir(follow_symlinks=False)),
                    key=str.casefold,
                )
            parent = path.parent.relative_to(self.root).as_posix() if relative_path else None
            return {
                "path": relative_path,
                "name": path.name,
                "parent": "" if parent == "." else parent,
                "folders": folders,
                "is_repository": self._is_checkout(directory),
            }

    def repository(self, relative_path: str) -> Path:
        with self._open(relative_path) as (directory, path):
            if not self._is_checkout(directory):
                raise ValueError("Choose a Git repository")
            return path
