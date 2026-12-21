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


def reserve_action(action, limit):
    """持有运行锁时，点击之前记录每日次数。响应不明确时不重复提交。"""
    import datetime
    import json
    import config
    path = config.DATA_DIR / "social-count.json"
    today = datetime.date.today().isoformat()
    state = json.loads(path.read_text()) if path.exists() else {}
    if state.get("date") != today:
        state = {"date": today}
    if state.get(action, 0) >= limit:
        raise RuntimeError("已达到今日操作上限，请人工核对账号状态")
    state[action] = state.get(action, 0) + 1
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def settled(name, points, cap):
    """积分页规则：双人/四人赛只按首局结算，未胜的 8 分不能靠重赛补齐。"""
    return points == cap or (name == "趣味答题" and (points, cap) == (8, 10))
