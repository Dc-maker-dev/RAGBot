# -*- coding: utf-8 -*-
"""账号管理：建管理员、发邀请码、看用户、调额度。

用法（在仓库根目录）：
    python scripts/auth_admin.py init --email 你@example.com --password 密码
    python scripts/auth_admin.py invite --note "给张三"
    python scripts/auth_admin.py list
    python scripts/auth_admin.py quota --email 某人@example.com --asks 50
    python scripts/auth_admin.py disable --email 某人@example.com

为什么是脚本不是网页：
    发邀请码、调额度是「管人」的动作，不该给一个能被穿透到公网的按钮。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ragbot import accounts  # noqa: E402


def cmd_init(args):
    user = accounts.create_admin(args.email, args.password)
    print(f"管理员已建：{user.email}（额度不限）")
    print("接下来发邀请码：python scripts/auth_admin.py invite --note \"给谁\"")


def cmd_invite(args):
    code = accounts.issue_invite(args.note or "")
    print(f"邀请码（只显示这一次）：{code}")
    print("发给对方，他在封面点「注册」填进去即可。一个码只能用一次。")


def cmd_list(args):
    rows = accounts.list_users()
    if not rows:
        print("还没有用户。先 init 建管理员。")
        return
    width = max(len(r["email"]) for r in rows)
    print(f"{'邮箱'.ljust(width)}  角色    今日提问  今日上传  每日额度")
    for r in rows:
        role = "管理员" if r["is_admin"] else "普通  "
        quota = "不限" if r["daily_quota"] == 0 else str(r["daily_quota"])
        status = "" if r["status"] == "active" else f"  [{r['status']}]"
        print(f"{r['email'].ljust(width)}  {role}  {r['asks_used']:>6}  "
              f"{r['uploads_used']:>5}     {quota}{status}")


def cmd_quota(args):
    accounts.set_quota(args.email, asks=args.asks)
    print(f"{args.email} 的每日提问额度改成：{'不限' if args.asks == 0 else args.asks}")


def cmd_passwd(args):
    accounts.set_password(args.email, args.password)
    print(f"{args.email} 的密码已改；他手上的登录状态全部失效，需要重新登录。")


def cmd_disable(args):
    accounts.set_status(args.email, "disabled")
    print(f"{args.email} 已停用；他手上的 token 立刻失效。")


def cmd_enable(args):
    accounts.set_status(args.email, "active")
    print(f"{args.email} 已恢复，需要重新登录。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="RAGbot 账号管理")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="建管理员账号")
    p.add_argument("--email", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("invite", help="发一次性邀请码")
    p.add_argument("--note", default="", help="备注：这个码给谁")
    p.set_defaults(func=cmd_invite)

    p = sub.add_parser("list", help="看用户和今日用量")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("quota", help="调每日提问额度（0 = 不限）")
    p.add_argument("--email", required=True)
    p.add_argument("--asks", type=int, required=True)
    p.set_defaults(func=cmd_quota)

    p = sub.add_parser("passwd", help="改密码（旧登录状态会失效）")
    p.add_argument("--email", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_passwd)

    p = sub.add_parser("disable", help="停用一个账号")
    p.add_argument("--email", required=True)
    p.set_defaults(func=cmd_disable)

    p = sub.add_parser("enable", help="恢复一个账号")
    p.add_argument("--email", required=True)
    p.set_defaults(func=cmd_enable)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except accounts.AuthError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
