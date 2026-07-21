# -*- coding: utf-8 -*-
"""手动刷新全部公司数据（命令行）。等价于后端的 POST /api/refresh。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from services.refresher import refresh_all


def main():
    print("刷新全部公司数据（统一事实 + 季度历史）...\n")
    def prog(tk, ok, msg):
        print(f"  {'✓' if ok else '✗'} {tk:<10}{msg}")
    ok, fail, _ = refresh_all(progress=prog)
    print(f"\n完成：{ok} 成功 / {fail} 失败")


if __name__ == "__main__":
    main()
