from __future__ import annotations

import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Protocol, Sequence

LineCallback = Optional[Callable[[str], None]]
PidCallback = Optional[Callable[[int], None]]


@dataclass
class ProcessResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    cancelled: bool = False
    timed_out: bool = False


class Runner(Protocol):
    def run(
        self,
        args: Sequence[str],
        *,
        on_stdout_line: LineCallback = None,
        on_stderr_line: LineCallback = None,
        cancel: Optional[threading.Event] = None,
        timeout: Optional[float] = None,
        idle_timeout: Optional[float] = None,
        on_spawn: PidCallback = None,
        on_exit: PidCallback = None,
    ) -> ProcessResult:
        ...


def _pump(stream, name: str, out: "queue.Queue") -> None:
    try:
        for line in iter(stream.readline, ""):
            out.put((name, line))
    finally:
        try:
            stream.close()
        finally:
            out.put((name, None))


class SubprocessRunner:
    """真实子进程执行器：并发读 stdout/stderr，支持取消、总超时、无输出超时。"""

    def __init__(self, encoding: str = "utf-8") -> None:
        self.encoding = encoding

    def _popen(self, args: Sequence[str]) -> subprocess.Popen:
        return subprocess.Popen(
            [str(a) for a in args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding=self.encoding,
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def run(
        self,
        args: Sequence[str],
        *,
        on_stdout_line: LineCallback = None,
        on_stderr_line: LineCallback = None,
        cancel: Optional[threading.Event] = None,
        timeout: Optional[float] = None,
        idle_timeout: Optional[float] = None,
        on_spawn: PidCallback = None,
        on_exit: PidCallback = None,
    ) -> ProcessResult:
        proc = self._popen(args)
        if on_spawn is not None:
            on_spawn(proc.pid)
        lines: "queue.Queue" = queue.Queue()
        threads = [
            threading.Thread(target=_pump, args=(proc.stdout, "stdout", lines), daemon=True),
            threading.Thread(target=_pump, args=(proc.stderr, "stderr", lines), daemon=True),
        ]
        for thread in threads:
            thread.start()

        stdout_parts = []
        stderr_parts = []
        active = len(threads)
        started = last_output = time.monotonic()
        cancelled = False
        timed_out = False

        try:
            while active > 0:
                now = time.monotonic()
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    break
                if timeout is not None and now - started > timeout:
                    timed_out = True
                    break
                if idle_timeout is not None and now - last_output > idle_timeout:
                    timed_out = True
                    break

                try:
                    name, line = lines.get(timeout=0.2)
                except queue.Empty:
                    continue
                if line is None:
                    active -= 1
                    continue

                last_output = time.monotonic()
                if name == "stdout":
                    stdout_parts.append(line)
                    if on_stdout_line is not None:
                        on_stdout_line(line)
                else:
                    stderr_parts.append(line)
                    if on_stderr_line is not None:
                        on_stderr_line(line)
        finally:
            if proc.poll() is None:
                if cancelled or timed_out:
                    self._terminate(proc)
                else:
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        self._terminate(proc)
            for thread in threads:
                thread.join(timeout=2)
            exit_hook = on_exit
            if exit_hook is None and on_spawn is not None:
                # 兼容仅传 sampler.add 绑定方法的调用方；显式传 on_exit 优先
                exit_hook = getattr(getattr(on_spawn, "__self__", None), "finish", None)
            if callable(exit_hook):
                # Popen 句柄尚未释放，趁内核对象还在把子进程最终写入量收割进采样器
                exit_hook(proc.pid)

        return ProcessResult(
            returncode=proc.returncode if proc.returncode is not None else -1,
            stdout="".join(stdout_parts),
            stderr="".join(stderr_parts),
            cancelled=cancelled,
            timed_out=timed_out,
        )

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
