"""搜索任务的编号与访问边界。

审核 0.9.24 点到的两件事：任务编号只有 4 位十六进制、随手能试出来；拿到编号
就能把别人的结果拉到自己会话里。这里把「谁能看见哪条任务」钉成可测的规则。
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.tasks import SearchOutcome, SearchTask, TaskStore  # noqa: E402

_ID_RE = re.compile(r"^s-\d{8}-\d{4}-[0-9a-f]{12}$")


class TaskIdTest(unittest.TestCase):
    def _store(self) -> TaskStore:
        return TaskStore(tempfile.mkdtemp(prefix="isplug-"), ttl_seconds=86400)

    def test_id_shape(self) -> None:
        task = self._store().new_task("g1", "u1")
        self.assertRegex(task.task_id, _ID_RE)

    def test_ids_do_not_repeat(self) -> None:
        """同一分钟内建的 500 个编号必须各不相同：原来的随机段只有 4 位。"""
        store = self._store()
        ids = {store.new_task("g1", "u1").task_id for _ in range(500)}
        self.assertEqual(len(ids), 500)


class TaskAccessTest(unittest.TestCase):
    """同群的人、以及当初搜图的那个人，才看得见这条任务。"""

    def setUp(self) -> None:
        self.store = TaskStore(tempfile.mkdtemp(prefix="isplug-"), ttl_seconds=86400)
        self.task = SearchTask(
            task_id="s-20261206-0000-abcdef012345",
            stream_id="group-1",
            user_id="user-1",
            status="done",
            outcome=SearchOutcome(status="ok"),
        )
        self.store._tasks[self.task.task_id] = self.task

    def test_owner_from_another_chat(self) -> None:
        found = self.store.get_for(self.task.task_id, stream_id="dm-9", user_id="user-1")
        self.assertIs(found, self.task)

    def test_same_chat_other_member(self) -> None:
        found = self.store.get_for(self.task.task_id, stream_id="group-1", user_id="user-2")
        self.assertIs(found, self.task)

    def test_stranger_in_another_chat(self) -> None:
        self.assertIsNone(
            self.store.get_for(self.task.task_id, stream_id="group-2", user_id="user-2")
        )

    def test_unknown_id(self) -> None:
        self.assertIsNone(
            self.store.get_for(
                "s-20261206-0000-ffffffffffff", stream_id="group-1", user_id="user-1"
            )
        )

    def test_plain_get_has_no_filter(self) -> None:
        """底层 get() 仍然只按编号取：过滤放在 get_for，别把两件事混在一起。"""
        self.assertIs(self.store.get(self.task.task_id), self.task)


if __name__ == "__main__":
    unittest.main()
