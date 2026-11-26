"""任务基类：统一 available / run / verify 三个方法。"""


class Task:
    name = ""
    cap = 0

    def available(self, scores: dict) -> bool:
        """今天还有额度吗。默认无条件，由 verify 兜底。"""
        return True

    def run(self) -> bool:
        """执行任务，返回流程是否走完（不代表一定得分）。"""
        raise NotImplementedError

    def __repr__(self):
        return f"<Task {self.name}>"
