# -*- coding: utf-8 -*-
# 【作品集摘录】TaTa AI 获客系统 · 脱敏展示片段（非完整源码）
# 战役编排 API：按大类启动/停止获客战役，统计转化漏斗与轮次。
# 展示点：把多个 worker 编排成可运营的获客战役，并量化效果。
# 业务背景与联系方式见仓库根目录 README.md

"""项目启动（页面上以前叫「大类战役台」）：选一个大类 → 按它把各获客渠道排成一条串行流水线 → 三层漏斗看进度。

这个文件只做两件 appcore/campaign.py 做不了的事：查数据库算「新增」、按渠道开关循环。
启停全部复用 routers/system.py 现成的出口（set_loop / loop_view / kill_pids / adb_busy），
本文件不起进程也不杀进程 —— 战役层自己长出一套启停，就会出现
「总控台停了、战役又把它拉起来」这种两份真相。（portable_selftest 会扫描这条规矩。）

安全边界（用户定的规矩）：本文件是**唯一**把循环 enabled 打开的地方，而且只有
`POST /campaign/start` 这一个入口能走到它，也就是「用户在页面上亲手点了开始战役」。
不在 import 时、不在 start_all、不在更新流程里开任何循环。
"""
import json
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from appcore import campaign, paths, procs, registry

from .. import models
from ..db import get_db
from . import system as S

router = APIRouter()

# 页面上「可选但默认不勾」的那几个：素材只往库里放待审；发布真的会往外发东西。
OPTIONAL_NOTE = {
    "stock_fetch": "可选：只往素材库放待审素材，不会对外发东西",
    "publish_web": "可选：会真的往抖音/小红书发布，勾选这一下必须是你自己点的",
    "publish_phone": "可选：会真的在手机抖音发布，勾选这一下必须是你自己点的",
}


def _opt_in_note(key):
    """战役不能替用户推翻他亲手做过的停用决定：微信的停用理由要在页面上说出来，
    并且服务端也要有一道确认门（光靠前端不勾，等于没有门）。"""
    w = registry.by_key(key) or {}
    if not w.get("opt_in"):
        return ""
    return w.get("opt_in_note") or "该渠道按你的要求处于停用中，勾选需要确认"


def _kw_list(keywords):
    """大类关键词的口径只有一处：worker 是按英文逗号切词的，页面算的个数必须和它一致。
    写成「a，b」（中文逗号）在 worker 眼里是 1 个词，在旧页面写法下也会被当成有词——
    这一条就是那类「看起来配好了，跑起来搜不到」的源头。"""
    return [k.strip() for k in (keywords or "").split(",") if k.strip()]


def _category_rows(db: Session):
    """大类下拉用：只列启用的，并把 sources 翻译成组件 key，页面才知道这一类能走哪些渠道。"""
    out = []
    for c in db.query(models.LeadCategory).order_by(models.LeadCategory.id).all():
        if not c.enabled:
            continue
        try:
            sources = json.loads(c.sources or "{}")
        except Exception:
            sources = {}
        keys = [campaign.SOURCE_KEY[s] for s in campaign.SOURCE_KEY if sources.get(s)]
        out.append({
            "id": c.id,
            "name": c.name,
            "keywords": (c.keywords or "").strip(),
            "kw_count": len(_kw_list(c.keywords)),
            "has_script": bool((c.script or "").strip()),
            "channels": keys,
        })
    return out


def _channel_rows():
    defaults = campaign.default_channels()
    # 大类编辑器要按 LeadCategory.sources 的键名勾选渠道（idlefish/qq/…，不是组件 key）。
    # 这份映射只有 SOURCE_KEY 一处真相：把它反查着随渠道发出去，前端就不再自己发明第二套。
    source_of = {v: k for k, v in campaign.SOURCE_KEY.items()}
    out = []
    for w in registry.WORKERS:
        key = w["key"]
        if key not in campaign.CATEGORY_KEYS and key not in OPTIONAL_NOTE:
            continue          # 客服/群发不参与战役：群发是一次性，客服是常驻
        if not w.get("schedulable"):
            continue
        out.append({
            "key": key,
            "name": w["name"],
            "desc": w["desc"],
            "group": w["group"],
            "adb": bool(w["adb"]),
            "default": key in defaults,
            "opt_in": bool(w.get("opt_in")),
            "note": _opt_in_note(key) or OPTIONAL_NOTE.get(key, ""),
            "interval_h": float(w.get("interval_h") or 0),
            "daily_rounds": w.get("daily_rounds"),
            "args": campaign.worker_args(key, None),
            "source": source_of.get(key, ""),
        })
    return out


@router.get("/campaign/options")
def options(db: Session = Depends(get_db)):
    """开战役之前页面要问的两件事：有哪些大类、有哪些渠道能排进战役（默认勾哪些由后端算）。"""
    return {"categories": _category_rows(db), "channels": _channel_rows()}


def _row(key):
    """战役里这一渠道的一行：注册表事实 + 现成的 loop_view + 进程在不在跑。"""
    w = registry.by_key(key) or {}
    row = {"key": key, "name": w.get("name", key), "desc": w.get("desc", ""),
           "adb": bool(w.get("adb")), "in_campaign": True,
           "running": bool(procs.find_pids(w.get("pattern", "")))}
    row.update(S.loop_view(key))
    # 战役清单里但循环被人在总控台手动关了：这一渠道实际上打不动
    row["muted"] = row["schedulable"] and not row["loop_enabled"]
    return row


@router.get("/campaign/status")
def status():
    camp = campaign.load_campaign()
    rows = [_row(k) for k in campaign.active_channels(camp)]
    return {
        "active": campaign.is_active(camp),
        "campaign": camp,
        "channels": rows,
        "phone_busy": S.adb_busy(),
        "quiet_now": S.in_quiet(),
        "quiet_hours": S.quiet_label(),
        "paused": S.scheduler_paused(),
        "scheduler_alive": S.system_thread_alive(),
    }


@router.post("/campaign/start")
def start(b: dict = Body(...), db: Session = Depends(get_db)):
    """按一个大类开战役：落意图 + 逐条开循环。整场战役只打一个大类（一部手机决定了这点）。"""
    cid = b.get("category_id")
    if not cid:
        return {"ok": False, "msg": "先选一个大类（本页「大类管理」里建好并启用）"}
    cat = db.query(models.LeadCategory).filter_by(id=int(cid)).first()
    if not cat:
        return {"ok": False, "msg": "大类 %s 不存在" % cid}
    if not cat.enabled:
        return {"ok": False, "msg": "大类「%s」是停用状态，先在本页「大类管理」里启用" % cat.name}
    # 空关键词的大类开进去只会空转：2026-10-11 那场战役打在「陈皮」（0 个词）上，
    # 五个渠道老老实实轮转了一遍、各自报 0，用户以为在获客。光靠前端禁用按钮不算门。
    if not _kw_list(cat.keywords):
        return {"ok": False, "msg": "大类「%s」还没填搜索关键词，渠道跑起来一个词都搜不到（只会空转）。"
                                   "先在本页「大类管理」给它填上关键词。" % cat.name}

    want = [k for k in (b.get("channels") or []) if k in registry.WORKER_MAP]
    if not want:
        return {"ok": False, "msg": "至少勾一个渠道"}
    bad = [k for k in want if not (registry.by_key(k) or {}).get("schedulable")]
    if bad:
        return {"ok": False, "msg": "%s 不参与循环，排不进战役" % "、".join(
            (registry.by_key(k) or {}).get("name", k) for k in bad)}
    # 服务端也拦一道：opt_in（微信）没有前端确认就不开，防止有人做出绕过停用决定的按钮
    gated = [k for k in want if (registry.by_key(k) or {}).get("opt_in")]
    if gated and not b.get("confirm_opt_in"):
        return {"ok": False,
                "msg": "%s 处于停用中：%s" % ("、".join(registry.by_key(k)["name"] for k in gated),
                                             "；".join(filter(None, [_opt_in_note(k) for k in gated])))}

    old = campaign.load_campaign()
    stopped = [k for k in campaign.active_channels(old) if k not in want]
    camp = campaign.save_campaign(cat.id, want, note=b.get("note") or "")
    rows = []
    launch = []
    for key in want:
        S.set_loop(key, True)               # 全场唯一把 enabled 打开的地方，且只有点战役才走到
        # 点了开战就当场跑第一轮：start_now 和渠道「启动」按钮是同一条出口，不等 interval_h。
        # 旧版只落意图、由调度线程按 6 小时间隔判定，客户几分钟后再点一次开战就像按钮坏了
        # （2026-10-30 实测：20:31 跑过一轮，20:34 再点开战，spawn 日志一条没多）。
        r = S.start_now(key)
        r["key"] = key
        launch.append(r)
        rows.append(_row(key))
    for key in stopped:                     # 换大类/换渠道：上一场战役里多出来的渠道收摊
        S.set_loop(key, False)
    names = "、".join(r["name"] for r in rows)
    msg = "战役已开启：大类「%s」→ %s；调度线程每 30 秒检查一次，一部手机串行轮转" % (cat.name, names)
    fired = [r["msg"] for r in launch if r.get("ok") or r.get("running")]
    blocked = [r["msg"] for r in launch if not (r.get("ok") or r.get("running"))]
    if fired:
        msg += "；已立刻拉起首轮：%s" % "、".join(fired)
    if blocked:
        msg += "；这几个没起来：%s" % "、".join(blocked)
    if stopped:
        msg += "；已收起 %s" % "、".join(registry.by_key(k)["name"] for k in stopped)
    if campaign.is_active(old) and old.get("category_id") != camp["category_id"]:
        msg += "（上一场战役的大类 %s 已换成本场）" % old.get("category_id")
    return {"ok": True, "msg": msg, "campaign": camp, "channels": rows,
            "launch": launch, "next_check_seconds": S.TICK_SECONDS}


@router.post("/campaign/stop")
def stop(b: dict = Body(None)):
    """停战役 = 逐条关循环 + 停掉正在跑的渠道进程（不新建第二套停止路径）。"""
    camp = campaign.load_campaign()
    keys = campaign.active_channels(camp)
    if not keys:
        return {"ok": True, "msg": "现在没有进行中的战役", "campaign": camp, "stopped": []}
    stopped = []
    for key in keys:
        S.set_loop(key, False)
        w = registry.by_key(key) or {}
        pids = procs.find_kill_pids(w.get("pattern", ""))
        if pids:
            S.kill_pids(pids)
        stopped.append({"key": key, "name": w.get("name", key), "pids": len(pids)})
    S.refresh_procs()
    campaign.clear_campaign()
    n = sum(s["pids"] for s in stopped)
    return {"ok": True,
            "msg": "战役已停止：%s%s" % ("、".join(s["name"] for s in stopped),
                                      "（停掉 %d 个进程）" % n if n else ""),
            "stopped": stopped}


def _new_map(db: Session, days: int, category_id=None):
    """「新增」= 这一天这个渠道写进 CRM 的线索数。按 Lead.platform 归到组件 key，
    认不出的来源（手工录入、客服来的）不计 —— 宁可少一列，不猜一个数。"""
    since = datetime.now() - timedelta(days=days)
    q = db.query(models.Lead).filter(models.Lead.created_at >= since)
    if category_id:
        q = q.filter(models.Lead.category_id == int(category_id))
    out = {}
    for lead in q.all():
        key = campaign.PLATFORM_KEY.get((lead.platform or "").strip())
        if not key or not lead.created_at:
            continue
        day = lead.created_at.strftime("%Y%m%d")
        out.setdefault(day, {})
        out[day][key] = out[day].get(key, 0) + 1
    return out


def _priv_today():
    """priv_counts.json 只有「日期→渠道→条数」，没有大类，所以触达这一列天生不能按类过滤。"""
    try:
        with open(paths.data_file("priv_counts.json"), encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    v = raw.get(time.strftime("%Y-%m-%d")) if isinstance(raw, dict) else None
    return v if isinstance(v, dict) else {}


@router.get("/campaign/funnel")
def funnel(category_id: int = Query(None), days: int = Query(7), db: Session = Depends(get_db)):
    """三层漏斗：抓取（worker 报的轮次）→ 新增（DB 线索）→ 触达（当日私信合计）。"""
    days = max(1, min(30, int(days or 7)))
    rounds = campaign.rounds_view(days=days, category_id=category_id or None)
    data = campaign.funnel_of(rounds, _new_map(db, days, category_id or None), _priv_today(),
                              today=time.strftime("%Y-%m-%d"), category_id=category_id or None)
    data["days_requested"] = days
    data["channels"] = [{"key": k, "name": (registry.by_key(k) or {}).get("name", k)}
                        for k in campaign.CATEGORY_KEYS]
    return data


@router.get("/campaign/rounds")
def rounds(days: int = Query(3), category_id: int = Query(None)):
    """每渠道每轮的原始记录（按天分桶，最多 7 天）：scanned=抓取/hit=命中/sent=发送/note=本轮原因。
    供 MCP/豆包诊断「上一轮为什么没获到客户」：某渠道 scanned=0 说明没抓到东西（看对应日志），
    hit=0 说明抓到了但没命中判定词（检查该大类关键词/判定词），hit>0 但客户没新增（查写入与去重）。"""
    days = max(1, min(7, int(days or 3)))
    raw = campaign.rounds_view(days=days, category_id=category_id or None)
    out = {}
    for day, rows in (raw or {}).items():
        out[day] = [{
            "key": r.get("key"),
            "name": (registry.by_key(r.get("key")) or {}).get("name", r.get("key")),
            "category_id": r.get("category_id"),
            "scanned": int(r.get("scanned") or 0),
            "hit": int(r.get("hit") or 0),
            "sent": int(r.get("sent") or 0),
            "note": r.get("note") or "",
            "ts": r.get("ts"),
        } for r in rows if isinstance(r, dict)]
    return {"days_requested": days, "category_id": category_id, "rounds": out}
