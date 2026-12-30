"""Bounded archive tools and no-replace publication on the destination volume."""
from contextlib import contextmanager
import os
from pathlib import Path
import selectors
import shutil
import stat
import subprocess
import time
import unicodedata


def _limit(name, default):
    value = int(os.environ.get(name, default))
    if value <= 0:
        raise ValueError(f'{name} 必须为正整数')
    return value


MAX_ENTRIES = _limit('FNOS_MAX_ENTRIES', 100_000)
MAX_BYTES = _limit('FNOS_MAX_EXPANDED_BYTES', 512 * 1024**3)
RESERVE = _limit('FNOS_MIN_FREE_BYTES', 256 * 1024**2)
MAX_LISTING = 32 * 1024**2
TAIL = 64 * 1024


class GuardError(ValueError):
    pass


def check_budget(count, size, destination=None, *, staged=False):
    if count > MAX_ENTRIES or size > MAX_BYTES:
        raise GuardError('归档条目数或展开容量超过限制')
    if destination is not None:
        needed = RESERVE if staged else RESERVE + size
        if shutil.disk_usage(destination).free < needed:
            raise GuardError('目标空间不足，已保留源包')


def _key(path):
    # Also protect case-insensitive and normalizing shared volumes.
    return unicodedata.normalize('NFC', str(path)).casefold()


def reserve(seen, path, is_dir):
    key = _key(path)
    if key in seen and not (is_dir and seen[key]):
        raise GuardError(f'目标重名，已拒绝覆盖：{path.name}')
    seen[key] = is_dir


def _raise_walk_error(exc):
    raise exc


def _tree(stage):
    count = size = 0
    for parent, dirs, files in os.walk(stage, onerror=_raise_walk_error):
        for name in dirs + files:
            path = Path(parent, name)
            info = path.lstat()
            directory = stat.S_ISDIR(info.st_mode)
            if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise GuardError('解压结果含有链接或特殊文件')
            count += 1
            size += 0 if directory else info.st_size
            check_budget(count, size)
            yield path, directory
    check_budget(count, size, stage, staged=True)


def run_tool(cmd, timeout, *, listing=False, cancelled=lambda: False, stage=None, progress=None):
    """Drain both pipes concurrently. Retain only a tail, or a bounded complete listing."""
    buffers = [bytearray(), bytearray()]
    deadline = time.monotonic() + timeout
    next_check = time.monotonic() + 0.5
    if cancelled():
        raise GuardError('已停止')
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as proc, selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ, 0)
        sel.register(proc.stderr, selectors.EVENT_READ, 1)
        try:
            while sel.get_map() or proc.poll() is None:
                if cancelled():
                    raise GuardError('已停止')
                if time.monotonic() > deadline:
                    raise subprocess.TimeoutExpired(cmd[0], timeout)
                if not sel.get_map():
                    time.sleep(0.05)
                    continue
                for key, _ in sel.select(0.1):
                    block = os.read(key.fd, TAIL)
                    if not block:
                        sel.unregister(key.fileobj)
                        continue
                    buf = buffers[key.data]
                    buf.extend(block)
                    if listing:
                        if len(buf) > MAX_LISTING:
                            raise GuardError('归档清单过大，已停止读取')
                    else:
                        del buf[:-TAIL]
                if stage is not None and time.monotonic() >= next_check:
                    for _ in _tree(stage):
                        if cancelled():
                            raise GuardError('已停止')
                    if progress:
                        progress(*(buf[-4096:].decode(errors='replace') for buf in buffers))
                    next_check = time.monotonic() + 1
        finally:
            if proc.poll() is None:
                # tar may have a decompressor subprocess in the same private group.
                try:
                    os.killpg(proc.pid, 9)
                except ProcessLookupError:
                    pass
                proc.wait()
        return subprocess.CompletedProcess([cmd[0]], proc.returncode,
                                           *(buf.decode(errors='replace') for buf in buffers))


@contextmanager
def _directory(path):
    """Traverse from / via pinned directory handles, never through a symlink."""
    # fnOS grants traversal, but not directory listing, above an app share.
    access = getattr(os, 'O_PATH', getattr(os, 'O_SEARCH', os.O_RDONLY))
    flags = access | os.O_DIRECTORY | os.O_NOFOLLOW
    if not path.is_absolute():
        raise GuardError('目标目录必须是绝对路径')
    fd = os.open('/', flags)
    try:
        for part in path.parts[1:]:
            if part == '..':
                raise GuardError('无效目录')
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def publish(outputs, cancelled, check_access):
    """Check every staged path before publishing any member of this batch."""
    seen = {}
    plan = []
    for stage, root in outputs:
        if root.resolve(strict=True) != root or stage.resolve(strict=True) != stage:
            raise GuardError('暂存或目标路径含有符号链接')
        for source, directory in _tree(stage):
            if cancelled():
                raise GuardError('已停止')
            dest = root / source.relative_to(stage)
            reserve(seen, dest, directory)
            if dest.resolve(strict=False) != dest:
                raise GuardError('目标路径含有符号链接')
            if os.path.lexists(dest) and not (directory and dest.is_dir()):
                raise GuardError(f'目标已存在，已拒绝覆盖：{dest.name}')
            plan.append((source, dest, directory))
    check_access({dest for _, dest, _ in plan})
    # A failed link never replaces another file, even if a competing writer
    # created it after preflight. Keep staging links until the whole batch lands.
    linked, created = [], []
    try:
        for source, dest, directory in plan:
            if cancelled():
                raise GuardError('已停止')
            with _directory(dest.parent) as fd:
                if directory:
                    try:
                        os.mkdir(dest.name, dir_fd=fd)
                        created.append((dest, os.stat(dest.name, dir_fd=fd, follow_symlinks=False)))
                    except FileExistsError:
                        if not stat.S_ISDIR(os.stat(dest.name, dir_fd=fd, follow_symlinks=False).st_mode):
                            raise GuardError(f'目标目录冲突：{dest.name}') from None
                    continue
                os.link(source, dest.name, dst_dir_fd=fd, follow_symlinks=False)
                linked.append((source, dest))
    except Exception:
        for source, dest in reversed(linked):
            try:
                with _directory(dest.parent) as fd:
                    if os.path.samestat(source.lstat(), os.stat(dest.name, dir_fd=fd, follow_symlinks=False)):
                        os.unlink(dest.name, dir_fd=fd)
            except OSError:
                # Never remove a replacement or follow a moved directory on rollback.
                pass
        for dest, identity in reversed(created):
            try:
                with _directory(dest.parent) as fd:
                    if os.path.samestat(identity, os.stat(dest.name, dir_fd=fd, follow_symlinks=False)):
                        os.rmdir(dest.name, dir_fd=fd)
            except OSError:
                pass  # A concurrent writer may already be using this directory.
        raise
