"""バックグラウンド bash の台帳（起動・増分の読み出し・終了時の停止）。"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from satsumaestro.osdep.process import adopt, isolate_kwargs, terminate_tree, tree_running
from satsumaestro.osdep.proctext import decode_output, readable_length, tail_start
from satsumaestro.osdep.shell import current_shell

BACKGROUND_TERMINATE_GRACE_S = 2.0
COMMAND_PREVIEW_CHARS = 80
UNREAD_TAIL_BYTES = 16_384


@dataclass
class BackgroundTask:
    """バックグラウンド bash 1 件の台帳エントリ。"""

    task_id: str
    command: str
    proc: asyncio.subprocess.Process
    log_path: Path
    read_offset: int = 0
    notified: bool = False
    waiter: asyncio.Task[int] | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.proc.returncode is None

    @property
    def command_preview(self) -> str:
        head = self.command[:COMMAND_PREVIEW_CHARS]
        return head + ("…" if len(self.command) > COMMAND_PREVIEW_CHARS else "")


class BackgroundProcessRegistry:
    """バックグラウンド bash の台帳。"""

    def __init__(self, log_dir: Path) -> None:
        self._log_dir = log_dir
        self._tasks: dict[str, BackgroundTask] = {}
        self._seq = 0

    async def spawn(self, command: str, *, cwd: Path, env: dict[str, str]) -> BackgroundTask:
        """``command`` をシェルでデタッチ起動し、台帳へ登録して返す。"""
        self._seq += 1
        task_id = f"bg-{self._seq}"
        self._log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self._log_dir / f"{task_id}.log"
        with log_path.open("wb") as fh:
            argv, shell_env = current_shell().launch(command, env)
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=shell_env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=fh,
                stderr=asyncio.subprocess.STDOUT,
                **isolate_kwargs(),
            )
            adopt(proc)  # Windows: 子ごとの Job に入れる
        task = BackgroundTask(task_id=task_id, command=command, proc=proc, log_path=log_path)
        task.waiter = asyncio.create_task(proc.wait())
        self._tasks[task_id] = task
        return task

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def known_ids(self) -> list[str]:
        return list(self._tasks)

    def read_new_output(self, task: BackgroundTask) -> str:
        """ログファイルの未読分を読み、既読オフセットを進める。"""
        # Windows では親が終わっても孫が書き足し得るので、Job が空になるまで書きかけを持ち越す。
        # 空かは読む前に見る（後に見ると、その間に書き終えて終わった字の前半だけを読み切る）
        shell_running = task.running
        finished = not tree_running(task.proc)
        try:
            with task.log_path.open("rb") as fh:
                fh.seek(task.read_offset)
                data = fh.read()
        except OSError:
            return ""
        keep = readable_length(data, shell_running=shell_running, finished=finished)
        # 持ち越す分と省く分も渡す（行の文字コードを、切る位置を決めたのと同じバイトで決める）
        data, held = data[:keep], data[keep:]
        task.read_offset += len(data)
        if len(data) <= UNREAD_TAIL_BYTES:
            return decode_output(data, after=held)
        start = tail_start(data, UNREAD_TAIL_BYTES, after=held)
        tail = decode_output(data[start:], before=data[:start], after=held)
        return f"[... {start} bytes of earlier unread output omitted ...]\n{tail}"

    def take_completed_unnotified(self) -> list[BackgroundTask]:
        """未通知のまま終了したタスクを返し、通知済みへマークする（1 回制御）。"""
        done = [t for t in self._tasks.values() if not t.running and not t.notified]
        for t in done:
            t.notified = True
        return done

    async def aclose(self) -> None:
        """残存プロセスを SIGTERM（猶予後 SIGKILL）で停止し、ログ置き場を片付ける。"""
        for t in self._tasks.values():
            # 終わった子も渡す（Windows は Job に残った孫を止める。POSIX は何もしない）
            await terminate_tree(t.proc, grace_s=BACKGROUND_TERMINATE_GRACE_S)
            if t.waiter is not None:
                try:
                    await t.waiter
                except asyncio.CancelledError:
                    pass
        shutil.rmtree(self._log_dir, ignore_errors=True)
