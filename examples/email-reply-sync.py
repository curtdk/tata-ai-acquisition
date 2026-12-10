# -*- coding: utf-8 -*-
# 【作品集摘录】TaTa AI 获客系统 · 脱敏展示片段（非完整源码）
# 真人回信识别：从邮箱只筛真人业务回信（排除验证码/营销/招聘猎头），写入 CRM「等我回话」。
# 展示点：噪声过滤规则、幂等去重、邮件与 CRM 的自动联动。
# 业务背景与联系方式见仓库根目录 README.md

"""真实回信 → CRM「已反馈」同步器。

用户定义：别人跟我有沟通、在等我回话 = 已反馈（replied）。
本脚本读 QQ 邮箱收件箱，只认「真人回信」，排除：
  - 我方系统自动发的邮件（【盯活】【获客值守】【客户回应】）
  - 验证码 / 登录 / 安全通知 / 营销（newsletter、促销）
  - 自己邮箱发的
识别出来的回信写成 CRM 的 Lead(status=replied, platform=邮箱)，
这样 TaTaCRM 客户页「↩️ 已回复」和 ml.html 的「等我回话」就能看到真实的人。

按「发件人邮箱 + 主题」去重；重复跑不会重复建客户。
用法：
  .venv-content/bin/python sync_replies.py            # 同步最近 200 封
  .venv-content/bin/python sync_replies.py --dry      # 只看会识别哪些，不写 CRM
"""
import email
import imaplib
import json
import os
import re
import sys
import urllib.request
from email.header import decode_header

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(os.path.dirname(BASE), "lead-monitor", "config.json")
API = "http://127.0.0.1:8001"

# 我方自动发件的关键字（出现在主题里）
SELF_NOTIFY = ("【盯活】", "【获客值守】", "【客户回应】", "客户回应】", "【GEO", "【有奖调研")
# 系统/验证码/营销 —— 这些不是「客户等我回话」
NOISE_SUBJECT = (
    "验证码", "登录验证", "security notice", "security alert", "登录提醒",
    "newsletter", "unsubscribe", "优惠", "促销", "折扣", "sale",
    "订阅", "退订", "欢迎注册", "重置密码", "账单", "发票", "e-receipt",
    "快递", "物流", "订单确认", "发货通知", "退款", "欠费", "续费", "消费报告",
    "周报", "态势报告", "小贴士", "解析记录", "停服", "备份", "恢复服务",
    "政策", "条款", "隐私", " vuln", "advisory", "security incident",
    "还款", "缴款", "征信", "信用", "立减金", "奖池", "邀请", "回馈",
    "活动", "特惠", "上线", "看点", "调研", "webinar", "highlights",
    "supply", "capitulation", "bitcoin", "bull", "私有", "释放",
)
# 机器发件域名（出现即排除）
NOISE_SENDER = (
    "noreply@", "no-reply@", "notification@", "donotreply@", "do_not_reply@",
    "mailer-daemon", "postmaster@", "newsletter@", "monitor@", "notice@",
    "insights@", "marketing@", "news@", "hello@", "info@", "admin@",
    "career@", "system@", "contact@", "edu@", "service.", "message.",
    "@github.com", "@aliyun.com", "@qq.com", "@binance.com", "@glassnode.com",
    "@tradingview.com", "@railway.app", "@discord.com", "@amap.com",
    "@shangri-lacircle.com", "@163.com",  # 我方 GEO 测试邮箱也是 163
)
# 真人回信的强信号：主题是回复，或正文是对话式短句
REPLY_SUBJECT = ("回复：", "re:", "Re:", "回复:", "转发的邮件")
# 招聘/猎头/求职往来 —— 这些不是「客户找我谈业务」，绝不能算「等我回话」
# 典型：对方来挖人（岗位+薪资+股权）、我方应聘被拒（HC/职位不合适）
RECRUIT_SUBJECT = ("招聘", "应聘", "职位", "岗位", "猎头", "求职", "简历", "curtdk")
RECRUIT_BODY = ("招聘", "职位", "HC", "岗位", "猎头", "薪资", "股权", "全职",
                "兼职", "简历", "应聘", "offer", "talent", "未来有合适", "暂无合适",
                "待遇", "入职", "候选人", "recruit")


def dec(raw):
    try:
        s = ""
        for chunk, enc in decode_header(str(raw or "")):
            s += chunk.decode(enc or "utf-8", "ignore") if isinstance(chunk, bytes) else str(chunk)
        return s.strip()
    except Exception:
        return str(raw or "")


def body_text(msg):
    try:
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    return re.sub(r"\s+", " ", (part.get_payload(decode=True) or b"")
                                  .decode(part.get_content_charset() or "utf-8", "ignore")).strip()
        return re.sub(r"\s+", " ", (msg.get_payload(decode=True) or b"")
                      .decode(msg.get_content_charset() or "utf-8", "ignore")).strip()
    except Exception:
        return ""


def sender_addr(frm):
    m = re.search(r"<([^>]+)>", frm)
    return (m.group(1) if m else frm).strip().lower()


def is_human_reply(frm, subj, my_mail, body=""):
    addr = sender_addr(frm)
    if my_mail in addr or addr in ("",):
        return False, "自己发的"
    if any(k in subj for k in SELF_NOTIFY):
        return False, "系统通知"
    if any(k in addr for k in NOISE_SENDER):
        return False, "机器发件"
    low = subj.lower()
    if any(k.lower() in low for k in NOISE_SUBJECT):
        return False, "系统/营销"
    # 招聘/猎头/求职往来不是业务客户：主题或正文命中即排除
    if any(k.lower() in low for k in RECRUIT_SUBJECT):
        return False, "招聘/求职"
    if any(k.lower() in (body or "").lower() for k in RECRUIT_BODY):
        return False, "招聘/求职正文"
    # 必须是真人回信：主题带 Re:/回复（对方在接着我发的邮件对话）
    is_reply = any(subj.strip().lower().startswith(k.lower()) for k in REPLY_SUBJECT)
    if not is_reply:
        return False, "非回信会话"
    return True, ""


def api(path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data,
                                 headers={"Content-Type": "application/json", "Host": "testserver"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())


def main():
    dry = "--dry" in sys.argv
    cfg = json.load(open(CFG_PATH, encoding="utf-8"))
    smtp = cfg["smtp"]
    my_mail = smtp["user"].lower()

    M = imaplib.IMAP4_SSL("imap.qq.com", 993, timeout=25)
    M.login(smtp["user"], smtp["password"])
    M.select("INBOX")
    typ, data = M.search(None, "ALL")
    uids = [int(x) for x in data[0].split()][-200:]
    candidates = []
    for u in uids:
        typ, md = M.fetch(str(u).encode(), "(RFC822)")
        msg = email.message_from_bytes(md[0][1])
        frm, subj = dec(msg.get("From", "")), dec(msg.get("Subject", ""))
        full_body = body_text(msg)
        ok, why = is_human_reply(frm, subj, my_mail, full_body)
        if not ok:
            continue
        preview = full_body[:300]
        candidates.append({"uid": u, "frm": frm, "addr": sender_addr(frm),
                           "subject": subj, "preview": preview})
    M.logout()

    print("识别到真人回信 %d 封：" % len(candidates))
    existing = api("/api/customers") if not dry else []
    known = {(x.get("nickname", "") + "|" + x.get("source_keyword", "")) for x in existing}

    added = 0
    for c in candidates:
        nick = c["addr"].split("@")[0] or c["frm"][:30]
        label = "%s｜%s" % (nick, c["subject"][:40])
        print("  · %s < %s > %s" % (c["addr"], c["subject"][:40], c["preview"][:60]))
        if dry:
            continue
        key = nick + "|" + "回信"
        if key in known:
            print("     （已在CRM，跳过）")
            continue
        body = {
            "nickname": nick,
            "platform": "邮箱",
            "status": "replied",
            "source_keyword": "回信",
            "notes": "邮箱回信：%s <%s>｜主题：%s｜%s" % (
                c["frm"], c["addr"], c["subject"], c["preview"]),
            "last_message": c["preview"],
        }
        r = api("/api/customers", body)
        print("     → CRM %s id=%s" % ("新建" if r.get("new") else "更新", r.get("id")))
        added += 1
        known.add(key)
    print("\n完成：%s %d 条" % ("预览" if dry else "写入CRM", len(candidates) if dry else added))


if __name__ == "__main__":
    main()
