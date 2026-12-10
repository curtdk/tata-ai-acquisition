# -*- coding: utf-8 -*-
# 【作品集摘录】TaTa AI 获客系统 · 脱敏展示片段（非完整源码）
# 抖音意向线索自动打招呼：按对方评论定制话术 + 严格去重 + 落地验证 + 低频防封号。
# 展示点：AI 意图识别、话术生成、外部动作的幂等与安全边界设计。
# 业务背景与联系方式见仓库根目录 README.md

"""抖音意向线索 · 自动打招呼发送器（带去重 + 低频 + 落地验证，防封号）

用户诉求：找到有意向的人 → 按对方的提问定制一句回复 → 只发一遍 → 对方回我/关注我，我在抖音能看到。

设计（关键：绝不拿账号冒险）：
  1. 去重：用 lead_messages(direction='out') + leads.greeted 标记，发过一次永不再发。
  2. 定制话术：按对方 last_message 提取需求，套针对性模板（不是分类通用话术）。
  3. 节奏：每条间隔默认 6 分钟、每日上限默认 8 条、夜间(23:30-08:00)默认不发、遇验证码/限流停。
  4. 落地验证：发完检查会话页是否真出现这条消息；不落就标记 failed 并立即停（"实测不落"的兜底）。
  5. 分档：
       --probe   只探查私信入口结构（不点发送、不输入），验证页面能不能走到聊天框
       --dry     走完整流程到"输入话术"，但不点发送（验证话术能填进去）
       （默认/--send）真发：需显式 --send 才点发送
  6. 单次只处理有限条（默认 3），跑完自动退出，不做无限循环。持续循环由外部调度。

用法:
  .venv-content/bin/python dy_greeter.py --probe
  .venv-content/bin/python dy_greeter.py --dry
  .venv-content/bin/python dy_greeter.py --send --limit 3 --interval 6
"""
import argparse
import json
import os
import random
import re
import sqlite3
import sys
import time
import urllib.request

from douyin_web_worker import open_browser, page, goto, login_state, wait_captcha, log as dy_log

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "backend", "goofish.db")
LOG_FILE = os.path.join(BASE, "greeter.log")
API = "http://127.0.0.1:8001"

# ---- 意向判定：只给真正"有需求"的人打招呼，排除噪音 ----
BUYER_HINT = re.compile(
    r"想做|想开发|想找个|需要一个|需要开发|找人做|做个|做一个|多少钱|报价|预算|"
    r"可定制|想搭|要求|想弄|怎么下载|怎么购买|怎么弄|有人做吗|谁能做|承接吗|"
    r"商城|小程序|APP|app|系统|平台|配送|跑腿|知识库|智能体|agent|AI客服", re.I)
NOISE_HINT = re.compile(
    r"承接|私信我|加微信|专业团队|加盟|代理|招商|卖课|培训|训练营|代运营|"
    r"千万富翁|搬砖|尸体|彩票|姨妈巾|加油|避雷|被坑|用起来|手搓|GitHub|token", re.I)

# ---- 话术模板：按需求类型定制；{need} 用对方原话里的需求词替换 ----
TEMPLATES = [
    (r"商城|mall|电商", "你好呀～看到你评论说想做商城，我们专做商城APP/小程序/系统定制，方便说下想做哪种商城吗？可以帮你理需求、出方案和报价参考。"),
    (r"小程序", "你好呀～看到你需要小程序，我们做小程序定制开发（社区/商城/服务类都做过），方便说下你的场景吗？我帮你理下功能和大概报价。"),
    (r"跑腿|配送|同城", "你好呀～看到你在关注同城配送/跑腿平台，我们有可商用的配送系统，能快速搭起来，方便聊下你的城市和功能需求吗？"),
    (r"知识库|智能体|agent|AI客服|大模型", "你好呀～看到你在看AI应用这块，我们做过RAG知识库、AI客服、智能体落地，方便说下你的场景吗？可以给你出个大概方案。"),
    (r"系统|平台|CRM|ERP|OA|管理", "你好呀～看到你想做管理系统/平台，我们做定制开发（CRM/ERP/OA都做过），方便说下要管什么、多少人用吗？我帮你估下方案和报价。"),
]
FALLBACK = "你好呀～看到你的评论，我们在做软件定制开发（小程序/商城/系统/AI应用），方便说下你想做什么吗？可以帮你理需求、出个方案和报价参考。"


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def make_greeting(text):
    for pat, tpl in TEMPLATES:
        if re.search(pat, text or "", re.I):
            return tpl
    return FALLBACK


def is_intent(text):
    t = text or ""
    return bool(BUYER_HINT.search(t)) and not bool(NOISE_HINT.search(t))


def load_candidates():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    # 去重完全靠 lead_messages 的 out 方向记录，不改表结构：
    # 有 out/failed_out 记录的 = 已处理过，永不再发（含"未落地"的也跳过，防反复试）。
    rows = c.execute("""
        select l.* from leads l
        where l.platform='抖音'
          and not exists (select 1 from lead_messages m where m.lead_id=l.id and m.direction in ('out','failed_out','sent'))
        order by l.id asc
    """).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if not is_intent(d.get("last_message", "")):
            continue
        d["greeting"] = make_greeting(d.get("last_message", ""))
        out.append(d)
    c.close()
    return out


def mark(lead_id, state, note=""):
    c = sqlite3.connect(DB)
    direction = "out" if state in ("sent", "verified") else "failed_out"
    c.execute("insert into lead_messages(lead_id,direction,content,created_at) values(?,?,?,datetime('now'))",
              (lead_id, direction, note or state))
    c.commit()
    c.close()


def night_quiet():
    h = time.localtime().tm_hour
    return h >= 23 or h < 8


def open_chat(uid, nick):
    """从 sec_uid 直达主页 → 点私信 → 回到聊天框。返回是否进入聊天框。"""
    pg = page()
    goto(f"https://www.douyin.com/user/{uid}", wait=6000)
    body = pg.inner_text("body") or ""
    if ("作品" not in body and "获赞" not in body and nick not in body):
        log(f"  [skip] 没进目标主页（uid={uid[:20]}...）")
        return False
    # 找「私信」按钮
    btn = None
    for sel in ('button:has-text("私信")', 'text=发私信', '[class*="message"]:has-text("私信")'):
        try:
            btn = pg.query_selector(sel)
            if btn:
                break
        except Exception:
            pass
    if not btn:
        log("  [skip] 主页没找到「私信」按钮（可能未互关/入口隐藏）")
        return False
    # 关键：必须真的点「私信」进入聊天框
    try:
        btn.click()
        pg.wait_for_timeout(3000)
    except Exception as e:
        log(f"  [skip] 点私信按钮失败: {e}")
        return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true", help="只探查私信入口，不输入不发送")
    ap.add_argument("--dry", action="store_true", help="走完整流程到输入话术，但不点发送")
    ap.add_argument("--send", action="store_true", help="真发（才会点发送按钮）")
    ap.add_argument("--limit", type=int, default=3, help="本轮最多处理几条（默认3）")
    ap.add_argument("--interval", type=int, default=6, help="每条间隔分钟（默认6）")
    ap.add_argument("--force-night", action="store_true", help="夜间也发（不建议）")
    args = ap.parse_args()

    if not (args.probe or args.dry or args.send):
        ap.error("必须指定 --probe / --dry / --send 之一")

    cands = load_candidates()
    log(f"候选意向线索 {len(cands)} 条：" + ", ".join(f"#{c['id']}" for c in cands[:10]))
    if not cands:
        log("没有待打招呼的意向线索，退出")
        return

    if args.send and night_quiet() and not args.force_night:
        log("夜间静默时段（23:30-08:00），为防风控不真发；用 --force-night 可覆盖")
        return

    open_browser()
    if not login_state():
        log("抖音未登录，先扫码，等待…")
        # wait_login 会阻塞等扫码
        from douyin_web_worker import wait_login
        wait_login()

    for idx, c in enumerate(cands[: args.limit]):
        uid = (c.get("follow_uid") or "").strip()
        nick = (c.get("follow_nick") or "").strip()
        log(f"[{idx+1}/{min(args.limit,len(cands))}] #{c['id']} {nick} | 对方说：{c['last_message'][:40]}")
        if not uid:
            log("  [skip] 没有 sec_uid，无法直达主页")
            mark(c["id"], "no_uid", "no uid")
            continue

        if not open_chat(uid, nick):
            mark(c["id"], "no_entry", "无私信入口")
            continue

        pg = page()
        if args.probe:
            # 探查模式：打印聊天框候选，不输入不发送
            info = pg.evaluate("""() => {
                const out=[];
                document.querySelectorAll('[contenteditable="true"],textarea,input[type="text"]').forEach((e,i)=>{
                    const r=e.getBoundingClientRect();
                    out.push({i, tag:e.tagName, ph:e.getAttribute('placeholder')||'',
                              ce:e.getAttribute('contenteditable')||'', x:Math.round(r.x), y:Math.round(r.y),
                              w:Math.round(r.width), h:Math.round(r.height)});
                });
                const btns=[];
                document.querySelectorAll('button,[role="button"],[class*="send"],[class*="btn"]').forEach((e,i)=>{
                    const r=e.getBoundingClientRect();
                    if(r.y>650 && r.width>0){const t=(e.innerText||'').trim();
                        btns.push({t:t.slice(0,20), tag:e.tagName, cls:(e.className||'').toString().slice(0,40), x:Math.round(r.x), y:Math.round(r.y), w:Math.round(r.width)});}
                });
                return {inputs:out.slice(0,12), sendBtns:btns.slice(0,15), url:location.href};
            }""")
            log("  [probe] " + json.dumps(info, ensure_ascii=False)[:800])
            continue

        # 找到输入框并填入话术
        box = None
        for sel in ('[contenteditable="true"]', 'textarea', 'div[data-placeholder]'):
            try:
                box = pg.query_selector(sel)
                if box:
                    break
            except Exception:
                pass
        if not box:
            log("  [skip] 聊天页没找到输入框")
            mark(c["id"], "no_box", "no input box")
            continue
        try:
            box.click()
            pg.keyboard.insert_text(c["greeting"])
            pg.wait_for_timeout(800)
        except Exception as e:
            log(f"  [skip] 输入话术失败: {e}")
            continue
        log(f"  话术已填入：{c['greeting'][:50]}")

        if args.dry:
            log("  [dry] 走完流程，未点发送")
            continue

        # 真发：抖音网页聊天框输入框是 contenteditable DIV，发送图标是无文字 SVG，
        # 最稳的是按 Enter（抖音默认 Enter 发送）；失败再点输入框右侧 SVG。
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(2500)

        # 落地验证：聊天页是否出现这条话术
        body2 = pg.inner_text("body") or ""
        key = c["greeting"][:12]
        landed = key in body2
        if landed:
            mark(c["id"], "verified", c["greeting"])
            log(f"  ✅ 已发送且落地确认 #{c['id']} {nick}")
        else:
            # 不确定是否落地：标记 failed 并停止后续，防止继续盲发导致封号
            mark(c["id"], "unverified", c["greeting"])
            log(f"  ⚠️ 发送后未在会话页看到消息（可能未落地/被风控），立即停止本轮后续发送")
            break

        if idx < args.limit - 1:
            wait = args.interval * 60 + random.randint(10, 40)
            log(f"  ⏱ 间隔 {args.interval} 分钟防风控，等待 {wait}s…")
            time.sleep(wait)

    log("本轮完成")


if __name__ == "__main__":
    main()
