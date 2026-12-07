"""队友测试账号：管理员开通、小汴梁不计每日次数。注册关闭时也能用。

python -m bianliang.accounts.team add <邮箱>...     新建账号并打印初始密码（邮箱已被注册时拒绝，整批不写入）
python -m bianliang.accounts.team reset <邮箱>...   重设队友账号的密码并打印（该账号所有设备需重新登录）
python -m bianliang.accounts.team list              列出队友账号
邮箱只作登录名，没有核实归属：队友账号不发邮件，「忘记密码」也不会发重设链接，改密码只能用 reset。
"""
from datetime import UTC, datetime
import secrets
import sys

from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from bianliang.accounts.models import Account
from bianliang.accounts.schemas import EmailAddress
from bianliang.accounts.security import password_hash
from bianliang.accounts.service import replace_password

ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def new_password():
    return "".join(secrets.choice(ALPHABET) for _ in range(10))


def normalized(email):
    try:
        return EmailAddress(email=email).email
    except ValidationError:
        raise SystemExit(f"不是有效的邮箱格式：{email}") from None


def add(session, email):
    if session.scalar(select(Account.account_id).where(Account.email == email)):
        raise SystemExit(f"这个邮箱已经注册过，不能开成队友账号：{email}")
    password = new_password()
    session.add(Account(email=email, password_hash=password_hash(password), agreement_version="team",
                        verified_at=datetime.now(UTC), unlimited_turns=True))
    return password


def reset(session, email):
    account = session.scalar(select(Account).where(Account.email == email, Account.unlimited_turns).with_for_update())
    if account is None:
        raise SystemExit(f"没有这个队友账号：{email}")
    password = new_password()
    replace_password(session, account, SecretStr(password))
    return password


def main(argv, session_factory):
    command, emails = (argv[0], [normalized(email) for email in argv[1:]]) if argv else (None, [])
    if command not in {"add", "reset", "list"} or (command == "list") != (not emails):
        raise SystemExit(__doc__)
    with session_factory() as session, session.begin():
        if command == "list":
            for email in session.scalars(select(Account.email).where(Account.unlimited_turns).order_by(Account.email)):
                print(email)
            return
        issued = [(email, (add if command == "add" else reset)(session, email)) for email in emails]
    for email, password in issued:
        print(f"{email}\t{password}")


if __name__ == "__main__":
    from bianliang.db import SessionLocal

    main(sys.argv[1:], SessionLocal)
