import argparse

from bianliang.accounts.config import AccountSettings, MailConfigurationError
from bianliang.accounts.mail import AccountMail, FAILURE_MESSAGES, MailDeliveryError, SMTPMailer, create_mailer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="发送一封 SMTP 自检邮件")
    parser.add_argument("--to", required=True)
    args = parser.parse_args(argv)
    try:
        mailer = create_mailer(AccountSettings())
        if not isinstance(mailer, SMTPMailer):
            raise MailConfigurationError("请设置 BL_MAIL_BACKEND=smtp")
        mailer.send(AccountMail(args.to, "check"))
    except MailConfigurationError as error:
        print(f"失败：{error}")
        return 1
    except MailDeliveryError as error:
        code = f"（SMTP {error.code}）" if error.code is not None else ""
        print(f"失败：{FAILURE_MESSAGES[error.reason]}{code}")
        return 1
    except ValueError:
        print("失败：账号或邮件配置无效")
        return 1
    print("已发送")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
