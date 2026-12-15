"""旧入口统一使用 runner 的锁、权限和恢复流程。"""
import sys
from runner import main

if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        sys.argv[1:] = ["--tasks", ",".join(sys.argv[1:])]
    sys.exit(main())
