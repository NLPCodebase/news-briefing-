"""163 邮箱 SMTP 发送。

0.5.x 起支持 docx 附件:
    - _build_message 根容器 multipart/alternative → multipart/mixed
    - 现有 text+html 装入子 multipart/alternative (整体挂到 mixed 下)
    - attachment_path 可选 docx, MIMEApplication + filename
"""
from __future__ import annotations

import logging
import smtplib
from datetime import date
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

from ..config import get_config, load_recipients
from ..models import Brief
from ..renderer import render_html, render_text

log = logging.getLogger("briefing.push.mail")


def _build_message(
    brief: Brief,
    subject: str,
    attachment_path: Path | None = None,
    include_body: bool = True,
) -> MIMEMultipart:
    """构造邮件。

    Args:
        brief:            商机日报对象
        subject:          邮件主题
        attachment_path:  可选 docx 附件 (如 信息收集.docx); 不传则无附件
        include_body:     True=渲染完整 markdown 正文 (classic 模式);
                          False=仅 "见附件。" 一行 (info 模式, 文档内容都在 docx 里)

    Returns:
        (msg, recipients)  二元组, msg 是 MIMEMultipart(mixed)
    """
    cfg = get_config()
    rcpts = load_recipients()
    to = rcpts.get("recipients", [])
    cc = rcpts.get("cc", []) or []
    bcc = rcpts.get("bcc", []) or []
    if not to:
        raise ValueError("recipients.yaml 中没有收件人")

    # 群发单显：主收件人写自己，其他人全部 BCC
    primary = to[0]
    all_recipients = to + cc + bcc

    # 0.5.x: 根容器 multipart/mixed 才能挂附件; text+html 装在子 multipart/alternative
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = formataddr((cfg.mail.from_name, cfg.mail.user))
    msg["To"] = primary
    if len(to) > 1:
        msg["Bcc"] = ", ".join(all_recipients[1:])  # 邮件头中保留 BCC 信息（部分客户端可见）
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="163.com")
    msg["X-Mailer"] = "706-market-briefing/0.5"

    # 正文: text + html 装入子 multipart/alternative, 整体挂到 mixed 下
    # include_body=False (info 模式) 只挂"见附件"一行, 不渲染 markdown 商机日报
    alt = MIMEMultipart("alternative")
    if include_body:
        text = render_text(brief)
        html = render_html(brief)
    else:
        # 极简正文: 仅一行"见附件", 完整内容都在 docx 附件里
        text = "见附件。\n"
        html = "<p>见附件。</p>"
    alt.attach(MIMEText(text, "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    msg.attach(alt)

    # 附件: 可选 docx (或其他二进制文件)
    if attachment_path is not None and attachment_path.is_file():
        with attachment_path.open("rb") as f:
            part = MIMEApplication(f.read())
        part["Content-Disposition"] = (
            f'attachment; filename="{attachment_path.name}"'
        )
        msg.attach(part)
        log.info(
            "已挂载附件: %s (%.1f KB)",
            attachment_path, attachment_path.stat().st_size / 1024,
        )

    return msg, all_recipients


def send_brief(
    brief: Brief,
    attachment_path: Path | None = None,
    include_body: bool = True,
) -> dict:
    """发送商机日报到所有收件人; 返回 SMTP 回执摘要。

    Args:
        brief:           商机日报
        attachment_path: 可选 docx 附件路径 (如 信息收集.docx)
        include_body:    True=完整 markdown 正文; False=仅"见附件"一行
    """
    cfg = get_config()
    subject = f"七〇六所市场商机日报 · {brief.date}"
    msg, recipients = _build_message(
        brief, subject,
        attachment_path=attachment_path,
        include_body=include_body,
    )

    log.info(
        "准备发送邮件: subject=%s, to=%d 人, 附件=%s, 正文=%s",
        subject, len(recipients),
        attachment_path.name if attachment_path else "无",
        "完整" if include_body else "仅见附件",
    )
    if cfg.mail.use_ssl:
        with smtplib.SMTP_SSL(cfg.mail.host, cfg.mail.port, timeout=30) as s:
            s.login(cfg.mail.user, cfg.mail.password)
            s.sendmail(cfg.mail.user, recipients, msg.as_string())
    else:
        with smtplib.SMTP(cfg.mail.host, cfg.mail.port, timeout=30) as s:
            s.ehlo()
            s.starttls()
            s.login(cfg.mail.user, cfg.mail.password)
            s.sendmail(cfg.mail.user, recipients, msg.as_string())
    log.info("邮件发送成功: %s", recipients)
    return {
        "ok": True,
        "recipients": recipients,
        "subject": subject,
        "attachment": str(attachment_path) if attachment_path else None,
    }


def send_error_notice(error_msg: str) -> None:
    """给主收件人发一封「运行异常」通知（不影响主流程）。"""
    cfg = get_config()
    rcpts = load_recipients()
    to = rcpts.get("recipients", [])
    if not to:
        log.warning("无收件人，跳过错误通知")
        return
    primary = to[0]

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"⚠️ 七〇六所市场商机日报运行异常 · {date.today():%Y-%m-%d}"
    msg["From"] = formataddr((cfg.mail.from_name, cfg.mail.user))
    msg["To"] = primary
    msg["Date"] = formatdate(localtime=True)

    text = f"市场商机日报任务执行失败：\n\n{error_msg}\n\n请检查 logs/ 目录下的日志。"
    html = f"""<p style='color:#b00'><b>⚠️ 市场商机日报运行异常</b></p>
<pre style='background:#f5f5f5;padding:8px'>{error_msg}</pre>
<p>请检查 logs/ 目录下的日志。</p>"""
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    try:
        if cfg.mail.use_ssl:
            with smtplib.SMTP_SSL(cfg.mail.host, cfg.mail.port, timeout=30) as s:
                s.login(cfg.mail.user, cfg.mail.password)
                s.sendmail(cfg.mail.user, [primary], msg.as_string())
        else:
            with smtplib.SMTP(cfg.mail.host, cfg.mail.port, timeout=30) as s:
                s.starttls()
                s.login(cfg.mail.user, cfg.mail.password)
                s.sendmail(cfg.mail.user, [primary], msg.as_string())
        log.info("已发送异常通知到 %s", primary)
    except Exception as e:  # noqa: BLE001
        log.exception("发送异常通知失败: %s", e)
