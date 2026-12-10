# -*- coding: utf-8 -*-
# 【作品集摘录】TaTa AI 获客系统 · 脱敏展示片段（非完整源码）
# 组件注册表：统一定义各获客/发布 Worker 的调度属性（间隔、每日上限、是否占手机、是否默认开）。
# 展示点：多平台自动化的统一编排与风控节奏控制。
# 业务背景与联系方式见仓库根目录 README.md

"""组件注册表：唯一一份「有哪些自动化组件」的清单。

放在 appcore 是因为打包后 entry.py/worker_main/procs 都要读它，而 appcore 绝不能
反向依赖 backend.app.routers.system（那是 FastAPI 路由，--worker 子命令不该拉起整套后端）。

循环调度字段（总控台的「循环」下拉）：
  schedulable   该组件能不能被定时重复（常驻型没有“跑完”概念，关掉）
  interval_h    默认间隔小时数，按各平台风控能接受的频率给
  daily_rounds  调度层每天最多跑几轮。闲鱼/QQ群内部本来有每日上限，可以给宽；
                微信、抖音、PC-QQ 的 worker 内部没有任何上限，必须在调度层封顶。
  loop_default  没被用户改过时的循环开关：只给素材抓取开（它只往库里放待审素材，
                不会对外发消息）；所有会私信/群发的渠道都要用户在页面上自己打开。
self_log=True 的 Worker 会自己往 LOG 里写：控制台就不能再把它的 stdout 重定向进同一个文件，
否则每条日志出现两遍（一份 UTF-8、一份 GBK 乱码）。
opt_in=True 的组件不进「项目启动」页的默认渠道清单（campaign.default_channels 读这一位）：
微信是按用户 2026-10-04 的要求停用的，编排层不能把他亲手停掉的东西默认打开。
opt_in_note 是给战役页照实显示的那句停用理由（服务端也有一道确认门，见 routers/campaign.py）。
"""

WORKERS = [
    {"key": "cs_worker", "name": "客服自动回复", "group": "客服",
     "script": "customer_service_worker.py", "pattern": "customer_service_worker",
     "args": [], "log": "cs_worker.log", "adb": False, "resident": True, "self_log": True,
     "schedulable": False, "interval_h": 0, "daily_rounds": None,
     "desc": "常驻：客户私聊按模板秒回，复杂问题转人工"},
    {"key": "xianyu_leads", "name": "闲鱼获客", "group": "获客",
     "script": "leads_worker.py", "pattern": "leads_worker",
     "args": [], "log": "leads_worker.log", "adb": True, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 2.0, "daily_rounds": 6,
     "desc": "按启用大类的关键词搜「个人闲置」，规则判定求购帖后私信（跑完自动退出）"},
    {"key": "qq_leads", "name": "QQ群获客（手机）", "group": "获客",
     "script": "qq_worker.py", "pattern": "qq_worker",
     "args": ["--scan", "8"], "log": "qq.log", "adb": True, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 4.0, "daily_rounds": 4,
     "desc": "扫描手机上已加入的软件类群，命中意向写CRM"},
    {"key": "qq_pc_leads", "name": "QQ群获客（PC）", "group": "获客",
     "script": "qq_pc_worker.py", "pattern": "qq_pc_worker",
     "args": ["--scan", "8"], "log": "qq_pc.log", "adb": False, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 6.0, "daily_rounds": 3,
     "desc": "扫描PC QQ会话，不占手机"},
    {"key": "wechat_leads", "name": "微信获客", "group": "获客",
     "script": "wechat_worker.py", "pattern": "wechat_worker",
     "args": ["--scan", "6"], "log": "wechat_worker.log", "adb": True, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 6.0, "daily_rounds": 2, "opt_in": True,
     "opt_in_note": "按你 2026-10-04 的要求暂停（私人微信号风险）",
     "desc": "扫描手机微信会话找软件/宠物需求"},
    {"key": "douyin_leads", "name": "抖音获客", "group": "获客",
     "script": "douyin_worker.py", "pattern": "douyin_worker",
     "args": ["--scan", "3"], "log": "douyin.log", "adb": True, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 4.0, "daily_rounds": 3,
     "desc": "刷关键词视频评论区，命中意向写CRM"},
    {"key": "douyin_web_leads", "name": "抖音获客（网页版）", "group": "获客",
     "script": "douyin_web_worker.py", "pattern": "douyin_web_worker",
     "args": ["--scan", "1"], "log": "douyin_web.log", "adb": False, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 6.0, "daily_rounds": 3,
     "desc": "PC浏览器搜关键词视频评论区，命中意向写CRM（不占手机）"},
    {"key": "dy_follow", "name": "抖音关注+私信", "group": "获客",
     "script": "follow_worker.py", "pattern": "follow_worker",
     "args": ["--interval", "10", "--limit", "3"], "log": "follow.log", "adb": False, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 2.0, "daily_rounds": 6, "loop_default": True,
     "desc": "自动处理CRM待关注客户：网页版按唯一ID直达关注（不占手机），每轮≤3个、间隔10分钟防风控；也可在CRM手动启动"},
    {"key": "qq_broadcast", "name": "QQ群发推广", "group": "获客",
     "script": "qq_broadcast.py", "pattern": "qq_broadcast",
     "args": [], "log": "qq_broadcast.log", "adb": True, "resident": False, "self_log": True,
     "schedulable": False, "interval_h": 0, "daily_rounds": None,
     "loop_note": "群发是一次性任务：点一次发一批（脚本内部还有每日3条上限），不做循环",
     "desc": "向已加入的软件类群发推广（每日限3条）"},
    {"key": "stock_fetch", "name": "素材抓取", "group": "内容工厂",
     "script": "stock_worker.py", "pattern": "stock_worker",
     "args": ["--all", "--limit", "2"], "log": "stock.log", "adb": False, "resident": False, "self_log": False,
     "schedulable": True, "interval_h": 12.0, "daily_rounds": 2, "loop_default": True,
     "desc": "按分类下载免版权视频 + 品牌角标包装，入库为待审"},
    {"key": "publish_web", "name": "发布（网页端 抖音/小红书）", "group": "发布",
     "script": "dy_publish.py", "pattern": "dy_publish",
     "args": [], "log": "publish.log", "adb": False, "resident": False, "self_log": False,
     "schedulable": True, "interval_h": 6.0, "daily_rounds": 3,
     "desc": "把已过审素材发到抖音/小红书（未过审自动跳过）"},
    {"key": "publish_phone", "name": "发布（手机抖音）", "group": "发布",
     "script": "douyin_publish_worker.py", "pattern": "douyin_publish_worker",
     "args": [], "log": "douyin_publish.log", "adb": True, "resident": False, "self_log": True,
     "schedulable": True, "interval_h": 8.0, "daily_rounds": 2,
     "desc": "push视频到相册后在手机抖音点发布"},
]

# 内部工具 worker：只由程序内部调用（商品采集页），不进总控台组件清单/战役渠道列表。
# 打包态必须靠 --worker key 启动（包里没有 .py 源码），所以也要进 WORKER_MAP 和 hiddenimports。
INTERNAL_WORKERS = [
    {"key": "pdd_collect", "name": "拼多多本地采集", "group": "内部",
     "script": "pdd_collect_worker.py", "pattern": "pdd_collect_worker",
     "args": [], "log": "pdd_collect.log", "adb": False, "resident": False,
     "self_log": False, "schedulable": False, "interval_h": 0, "daily_rounds": None,
     "desc": "商品采集页调用的本机浏览器采集器（不出现在总控台组件清单）"},
]

WORKER_MAP = {w["key"]: w for w in WORKERS + INTERNAL_WORKERS}


def by_key(key):
    return WORKER_MAP.get(key)


def _stem(spec):
    import os
    return os.path.splitext(os.path.basename(spec or ""))[0]


def by_script(spec):
    """按脚本名、脚本全路径或 stem 找组件；也能直接传 key（页面/接口常这么传）"""
    if not spec:
        return None
    if spec in WORKER_MAP:
        return WORKER_MAP[spec]
    stem = _stem(spec)
    for w in WORKERS + INTERNAL_WORKERS:
        if stem in (w["script"], _stem(w["script"]), w["pattern"]):
            return w
    return None


def key_for(spec):
    w = by_script(spec)
    return w["key"] if w else ""


def module_of(entry):
    """打包态 import 的模块名。注册表里 pattern 恒等于脚本 stem，
    所以这里不需要新增字段，也不会出现「改了 key 忘了改模块名」的裂缝。"""
    return entry["pattern"]


def worker_modules():
    return [module_of(w) for w in WORKERS]


def internal_worker_modules():
    """内部 worker 的 import 名，只给 PyInstaller hiddenimports 用。"""
    return [module_of(w) for w in INTERNAL_WORKERS]
