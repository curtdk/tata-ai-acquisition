# -*- coding: utf-8 -*-
# 【作品集摘录】TaTa AI 获客系统 · 脱敏展示片段（非完整源码）
# 线索与分类管理 API：主分类（关键词/意向词/话术/渠道开关）与线索 CRUD。
# 展示点：可配置的获客策略——分类即需求，改配置不改代码。
# 业务背景与联系方式见仓库根目录 README.md

"""关键词找客户自动私信：配置（大类联动CRM） + 触发 + 状态 + AI筛选"""
import json
import os
import re
import subprocess
from fastapi import APIRouter, Body, Depends
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from .. import models
from ..db import get_db

from appcore import campaign, paths, procs

router = APIRouter()

CONFIG_FILE = paths.data_file("leads_config.json")
LOG_FILE = paths.log_file("leads_worker.log")
PENDING_FILE = paths.data_file("ai_pending.json")
DECISION_FILE = paths.data_file("ai_decisions.json")

DEFAULT_CONFIG = {
    "keywords": ["求软件定制开发", "收猫窝垫", "求猫窝推荐"],
    "scripts": {
        "软件": "你好，看到您在找软件定制开发，我们这边可以沟通定制开发，也可以先测试我们自己研发的AI产品（店铺和沟通工具都是自研的）～方便的话聊聊需求？",
        "猫": "你好，看到您在找猫窝/猫垫，我家有加厚珊瑚绒猫窝垫，源头工厂直发、全新包邮，小号¥9.9，三款都现货，需要了解下吗～",
    },
    "max_per_day": 5,
}


def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return DEFAULT_CONFIG


def save_config(c):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)


def find_worker_pids():
    return procs.find_pids("leads_worker")


def tail_log(n=30):
    try:
        if not os.path.exists(LOG_FILE):
            return []
        with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        return [l.rstrip() for l in lines[-n:]]
    except Exception as e:
        return ["读取日志失败: %s" % e]


@router.get("/leads/config")
def get_config():
    c = load_config()
    pids = find_worker_pids()
    return {**c, "running": bool(pids)}


@router.post("/leads/config")
def set_config(cfg: dict = Body(...)):
    c = load_config()
    c.update({k: v for k, v in cfg.items() if k in ("keywords", "scripts", "max_per_day")})
    save_config(c)
    return {"ok": True}


@router.post("/leads/run")
def run(keyword: str = Body("", embed=True), dry: bool = Body(False, embed=True),
        ai: bool = Body(False, embed=True),
        category_id: int = Body(None, embed=True), db: Session = Depends(get_db)):
    if find_worker_pids():
        return {"ok": False, "msg": "已有任务在运行（战役或手动，等它跑完或先停止）"}
    # 战役锁定大类：页面没指定大类时，跟随「启动项目」当前战役的大类
    if not category_id:
        camp = campaign.load_campaign()
        if campaign.is_active(camp) and camp.get("category_id") and "xianyu_leads" in camp.get("channels", []):
            category_id = camp["category_id"]
    # 大类联动：从CRM大类取关键词+话术写入配置，worker直接读
    if category_id:
        cat = db.query(models.LeadCategory).get(category_id)
        if cat:
            c = load_config()
            kws = [k.strip() for k in (cat.keywords or "").split(",") if k.strip()]
            if keyword:
                kws = [keyword]
            if kws:
                c["keywords"] = kws
                c["scripts"] = {cat.name: cat.script or DEFAULT_CONFIG["scripts"].get(cat.name, "")}
                save_config(c)
    if not keyword:
        c = load_config()
        keyword = c["keywords"][0]
    extra = [keyword]
    if dry:
        extra.append("--dry")
    if ai:
        extra.append("--ai")
    try:
        procs.spawn("xianyu_leads", extra)
        return {"ok": True, "msg": "任务已启动: %s%s%s" % (keyword, "（AI筛选）" if ai else "", "（测试不发送）" if dry else "")}
    except Exception as e:
        return {"ok": False, "msg": "启动失败: %s" % e}


# ---------- AI 筛选 ----------
@router.get("/leads/ai/pending")
def ai_pending():
    if os.path.exists(PENDING_FILE):
        try:
            with open(PENDING_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []


@router.get("/leads/ai/shot/{task_id}")
def ai_shot(task_id: str):
    pend = ai_pending()
    for p in pend:
        if p.get("task_id") == task_id and os.path.exists(p.get("shot", "")):
            return FileResponse(p["shot"], media_type="image/png")
    return {"ok": False, "msg": "截图不存在"}


@router.post("/leads/ai/decide")
def ai_decide(b: dict = Body(...)):
    """写AI决策：{task_id, action: click|contact|skip|stop, x, y, note}"""
    tid = b.get("task_id", "")
    if not tid:
        return {"ok": False, "msg": "缺少task_id"}
    dec = {}
    if os.path.exists(DECISION_FILE):
        try:
            with open(DECISION_FILE, "r", encoding="utf-8") as f:
                dec = json.load(f)
        except Exception:
            dec = {}
    dec[tid] = {
        "action": b.get("action", "skip"),
        "x": b.get("x"),
        "y": b.get("y"),
        "note": b.get("note", ""),
        "ts": time_str(),
    }
    with open(DECISION_FILE, "w", encoding="utf-8") as f:
        json.dump(dec, f, ensure_ascii=False, indent=1)
    return {"ok": True, "msg": "决策已写入 %s" % tid}


def time_str():
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@router.post("/leads/stop")
def stop():
    pids = find_worker_pids()
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
        except Exception:
            pass
    return {"ok": True, "msg": "已停止 %d 个任务进程" % len(pids)}


@router.get("/leads/status")
def status():
    pids = find_worker_pids()
    return {"running": bool(pids), "log_tail": tail_log(), "pids": pids}
