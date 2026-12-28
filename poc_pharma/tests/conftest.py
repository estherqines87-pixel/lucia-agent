"""测试全局环境：审批门默认旁路（APPROVAL_GATE=0）+ 验签密闭化。

单测不该连真 Postgres——风控拦截类测试只验「拦没拦+话术」，审批建单走专测
（test_security_batch4 用假连接显式开门）。其余 env 不动，保持与历史行为一致。
"""
from __future__ import annotations

import os

import pytest

# 在独立工作区（git worktree）里推送时，git 会给推送检查带上 GIT_DIR 等变量，指着真仓库；有些测试要在临时目录里建仓库、
# 提交、改配置——带着这些变量跑，写的就是真仓库（假提交进了分支、core.bare 被改成 true）。
for _k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"):
    os.environ.pop(_k, None)

os.environ.setdefault("APPROVAL_GATE", "0")
# 验签密闭化：宿主 .env 配了真 FEISHU_VERIFICATION_TOKEN 后，裸发事件的webhook 测试会被拒——套件不该依赖宿主密钥。验签逻
# 辑本身有专测（test_ops_batch5显式传 token / test_alert_bridge 多 token），这里清空让其余测试保持宽松模式。
os.environ["FEISHU_VERIFICATION_TOKEN"] = ""
# webhook 未配 token 改为 prod fail-closed——单测是 dev 语境，显式声明保持宽松（fail-closed 行为专测在
# test_day56_audit_fixes，自己控制 APP_ENV）。
os.environ.setdefault("APP_ENV", "dev")
os.environ["FEISHU_CONCIERGE_APP_ID"] = ""  # Ann 凭据不进单测：晨会 1.5 环节别打真容器
# 对话记忆默认关：单测无 Redis，开着会让 4 Agent 的 _ask_once 测试反复撞2s 连接超时拖慢全套件。记忆逻辑专测（
# test_chat_memory）自己 setenv 开。宿主 .env 经 main.py 的 load_dotenv(override=False) 渗进测试环境（顺序相关的假绿/假
# 红元凶）——涉及注册链的开关在此预置，load_dotenv 不覆盖已存在值 → 单测行为与宿主 .env 解耦。
os.environ.setdefault("FF_SIGNUP_INVITE", "0")
os.environ.setdefault("FF_CHAT_MEMORY", "0")
# 会话历史底账默认关：单测无 Postgres，开着会让每个 append 测试去连真库拖慢/报噪。会话历史专测（test_conversation_store）
# 自己 monkeypatch _enabled 开。
os.environ.setdefault("FF_CONVO_ARCHIVE", "0")
os.environ.setdefault("FF_GROUP_FREECHAT", "0")  # 群同事感默认关(密闭)；专测显式开
os.environ.setdefault("FF_SEMCACHE", "0")  # 语义缓存默认关(密闭)；专测显式开
os.environ.setdefault("REVIEWER_PRECHECK", "0")  # 审查员预检默认关(密闭,防单测发真请求)；专测显式开
os.environ.setdefault("FF_BG_YIELD", "0")  # 后台让配额默认关(密闭,防单测敲中央)；专测显式开
os.environ.setdefault("BITABLE_DLQ", "0")  # 台账死信默认关(密闭,防单测写真库)；专测显式开
os.environ.setdefault("AUDIT_DB", "0")     # 留痕落库默认关(密闭,同上)；专测显式开
os.environ.setdefault("INCIDENT_LEDGER", "0")  # 事件台账默认关(密闭·不连库不落兜底)；专测 test_v1105_incident_ledger 显式开
os.environ.setdefault("FF_AUTO_MEMORY", "0")  # 自动记忆 出厂默认开：单测无库无模型，默认关(密闭)；专测显式开
os.environ.setdefault("FF_COLLEAGUE_HABITS", "0")  # 同事性格养成 默认开：单测无库，默认关(密闭)；专测 test_*habits* 显式开
os.environ.setdefault("FF_CLOCK_CONTEXT", "0")  # 「今天几号」块默认关：十几条旧测试断言 cached_system 单块；专测显式开
os.environ.setdefault("AI_WORKLOG", "0")  # AI 工作日志出厂开：单测无库，默认关(密闭)；专测 test_c6_* 显式开（内存后端）
os.environ.setdefault("MEMORY_GUARD", "0")  # 记忆把关出厂开：单测无库无判断引擎，默认关(密闭·＝与没有它时逐字节相同)；专测 test_d1_memory_guard 显式开
os.environ.setdefault("RISK_CONTEXT", "0")  # 风控先看懂整段再定（E12）出厂开：单测无模型无缓存库，默认关(密闭·＝与原来逐字节同一条路)；专测 test_e12_risk_context 显式开
os.environ.setdefault("UPLOAD_VAULT", "0")  # 对话上传原件留存默认关(密闭·不写盘不连库)；专测 test_upload_vault_1106 显式开
os.environ.setdefault("HUB_DEL_RECHECK_SEC", "0")  # 删会话后延时复删默认关(密闭·不留睡着的后台任务)；专测显式开
os.environ.setdefault("FF_CONVO_CONTINUITY", "0")  # 对话中枢整段记录默认关(密闭·不连库不碰缓存库)；专测 test_v1106_convo_continuity 显式开
os.environ.setdefault("FF_THINKING", "0")  # 先想再答 出厂默认开：旧测试按改前请求参数（max_tokens 原值·无 thinking）断言；专测 test_v1107_claude_mode 显式开
# 计算沙箱 出厂默认开：单测不连计算容器、Atlas 每轮也不去问 main（密闭）；专测 test_compute_* 自己替身 / 打开
os.environ.setdefault("FF_COMPUTE_SANDBOX", "0")
os.environ["LUCIA_COMPUTE_SOCK"] = ""
# 全渠道串进业务视图 / 对话抽业务事实：出厂开，单测无库无地基 → 默认关（密闭·不留后台任务）；专测 test_c11_* 显式开
os.environ.setdefault("OMNI_CHANNEL", "0")
os.environ.setdefault("BIZ_FACTS", "0")
# 价格模型老库补列（ensure_price_schema）在单测里一律视为已补：否则报价/合同/查价链路会去敲真库
# （本机有 Postgres 时报 InvalidPasswordError 噪音、没有时等超时）。要测补列本身的用例自己把它置回 False。
import poc_pharma.db.db_client as _dbc  # noqa: E402

_dbc._PRICE_SCHEMA_DONE = True
# A：飞书内部工作区 ID 已外置到 env（真值只在 .env·不进 git/镜像）。单测用**假值**强制注入（force-set·防宿主 .env 真值
# 泄进测试），让 workspace/ledger_links 有确定性可断言的值。
os.environ["FEISHU_LEDGER_APP_TOKEN"] = "tk_test_ledger"
os.environ["FEISHU_LEDGER_TENANT"] = "tenanttest"
for _slug in ("quotation", "contract", "follow_up", "combo", "product_image", "marketing_ppt",
              "enterprise_visual", "inventory", "periodic_report", "management_advice", "analytics"):
    os.environ[f"FEISHU_TID_{_slug.upper()}"] = f"tid_{_slug}"
# 飞书加密 key 强制清空（pop 而非 setdefault）——.env 配了 5 个真 Encrypt Key,会经 shell 环境泄进单测让
# encryption.enabled() 误为真;加密专测(test_day57_batch12)自己 setenv。
os.environ.pop("FEISHU_ENCRYPT_KEY", None)
os.environ.pop("FEISHU_ENCRYPT_KEYS", None)
# 运维值守应用：中央 .env 存了真凭证后经 load_dotenv(override=False) 渗进单测会让告警真发飞书——置空串（不是 pop：空串挡
# 得住 load_dotenv）；专测（test_v1105_运维值守）自己 monkeypatch.setenv。
for _k in ("FEISHU_OPS_APP_ID", "FEISHU_OPS_APP_SECRET", "FEISHU_OPS_VERIFICATION_TOKEN", "FEISHU_OPS_ENCRYPT_KEY"):
    os.environ[_k] = ""
# Argus（安全值守）的飞书凭证同理置空（专测 test_v1105_argus_* 自己 monkeypatch.setenv）；巡查循环在单测里不起
for _k in ("FEISHU_ARGUS_APP_ID", "FEISHU_ARGUS_APP_SECRET"):
    os.environ[_k] = ""
# RBAC 权限分级默认关（密闭）——.env 若配了 FF_RBAC/RBAC_MEMBERS 会泄进单测让 guard误拦既有 run_tool 测试；权限专测（
# test_day58_rbac）自己 setenv 开。
os.environ.pop("FF_RBAC", None)
os.environ.pop("RBAC_MEMBERS", None)
os.environ.pop("RBAC_DEFAULT_ROLE", None)
# 消息聚合默认关（密闭）——开着会让 webhook 文本消息走 debounce 窗口（异步定时器），现有「handled→add_task」类测试拿不到
# 即时派发；聚合专测（test_day58_aggregate）自己 setenv 开。
os.environ.setdefault("FF_MSG_AGGREGATE", "0")
# 单测密闭化：webhook「handled」类测试的后台任务会打 ORCHESTRATOR_URL——本机容器在跑时会误打真 Nova （慢 + 真烧 LLM）；
# Redis 容器主机名在宿主机上 DNS 超时也拖慢套件。两者都指到本机关闭端口（瞬时 connection refused，走异常兜底分支）。
os.environ.setdefault("ORCHESTRATOR_URL", "http://127.0.0.1:9/ask")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:9/0")
os.environ.setdefault("COVER_DELAY_SECONDS", "0")  # 代班哨延迟归零：别让 webhook 测试睡 12s
# 计费真值下沉中央后，points.py 代码默认改成中性占位(1.0·不泄真锚点)。测试需真锚点/倍率/汇率验 billing 数学，此处显式钉
# 住（测试源码有真值无妨——泄漏风险只在客户镜像 .so）。
os.environ.setdefault("POINTS_YUAN_PER_POINT", "0.01")
os.environ.setdefault("POINTS_TOKEN_MARKUP", "1.4")
os.environ.setdefault("POINTS_USD_CNY", "7.2")
# Jev 判断模型的 key 预置为空——宿主 .env 现在有真 key（存入），经 main.py 的load_dotenv(override=False) 渗进来会让
# judge.enabled() 为真 → 单测真打 api.typesafe.ai（全量跑时test_resume_screener 的假简历被真 Jev 判成「不是简历」→ 分数
# 0 的顺序相关假红）。setdefault 空串即 judge.configured()=False=全链静默；判断模型专测（test_judge_model）自己
# monkeypatch.setenv 开。
os.environ.setdefault("TYPESAFE_API_KEY", "")
# 判断引擎中继——单测里凡设了 SOUL_REMOTE_URL+SOUL_TOKEN 的（渠道接入/投射等）都会让judge 真去连中央，连不上触发熔断 60
# 秒，把后面所有判断专测挡成「一个请求都没发」（顺序相关假红）。默认关；中继专测 test_judge_relay_1017 自己 delenv 打开。
os.environ.setdefault("JEV_RELAY", "0")


# 宿主机留痕文件绝不让单测写：patrol_store.audit 的第二份落在 PATROL_AUDIT_FILE；单测一加载它们，之后整个进程的留痕就写
# 进真文件。补录事件记录前查出：真文件 3817 行里 3400+ 行是单测假记录（sig-0123456789abcdef / p1 / 203.0.113.9 …）。
_HOST_TMP = __import__("tempfile").mkdtemp(prefix="lucia_test_host_")
# 宿主告警脚本 scripts/notify_.py 经 `docker exec <缓存库容器>` 往真缓存库写服务方后台播报流——单测（含子进程跑脚本）一
# 律指向不存在的容器（测试发的「hi」写进了真播报流，服务方后台网页一直弹「运维值守播报 hi」）中央 .env 写进了 /admin 的
# CF 后台保护三项（ADMIN_REQUIRE_CF=1 等）→ main.load_dotenv() 会把它们带进单测，所有走 /admin 的网关测试被拦成 403。置
# 空串挡住 load_dotenv（空串≠"1"＝不开）；CF 验签专测（test_v1113_admin_cf_jwt）自己 monkeypatch.setenv。
for _k in ("ADMIN_REQUIRE_CF", "ADMIN_CF_TEAM_DOMAIN", "ADMIN_CF_AUD"):
    os.environ[_k] = ""
# 中央 .env 的更新闸两项（FF_UPDATES_GATE=1 + UPDATES_FEED_SECRET）同样经 load_dotenv 渗进单测 → 网关清单回包多出带取货
# 证（当前秒 + 有效期）的下载地址，test_b1_rollout 对拍跨过整秒就差一位数（推送前全量偶发红·CI 无 .env 不红）。置空串＝
# 关（与没配逐字节一样）；更新闸专测（test_update_feed / *_manifest_sig / *_doors_u3 等）自己 monkeypatch.setenv。
for _k in ("FF_UPDATES_GATE", "UPDATES_FEED_SECRET"):
    os.environ[_k] = ""
os.environ["NOTIFY_Boss_KV_CONTAINER"] = "lucia-test-no-such-kv-container"
os.environ["PATROL_AUDIT_FILE"] = os.path.join(_HOST_TMP, "audit.jsonl")
os.environ["AUTOFIX_ROOT"] = os.path.join(_HOST_TMP, "lucia_autofix")


@pytest.fixture(autouse=True)
def _host_audit_file_sandboxed(monkeypatch):
    """每条测试开头把留痕文件 / 告警脚本的缓存库容器指回测试用的（防上一条测试改环境后串到下一条）。"""
    monkeypatch.setenv("PATROL_AUDIT_FILE", os.path.join(_HOST_TMP, "audit.jsonl"))
    monkeypatch.setenv("NOTIFY_Boss_KV_CONTAINER", "lucia-test-no-such-kv-container")
    yield


@pytest.fixture(autouse=True)
def _reset_billing_cfg():
    """T1：清 points._CFG（运行时中央注入的内存缓存，优先级高于 env）——防某测试注入后污染后续测试。"""
    from poc_pharma.shared import points
    points._CFG.clear()
    yield
    points._CFG.clear()


@pytest.fixture(autouse=True)
def _reset_tenant_cache(monkeypatch):
    """企业租户隔离全局态：①清 own_eid 缓存 ②清 FF_MULTI_TENANT/INSTANCE_ENTERPRISE_ID env——默认每个用例=单租户（同部署客户），
    要测多租户的用例自己 setenv FF_MULTI_TENANT=1。防 .env(中央设了=1)或某测试 setenv 泄漏污染后续单租户假设的用例。"""
    from poc_pharma.shared import tenant
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()
    yield
    tenant.reset_cache()


@pytest.fixture(autouse=True)
def _small_disk_reserve(monkeypatch):
    """CI ：上传按「本机剩余磁盘 − 余量（默认 20GB / 5%）」放行，GitHub 托管机器空余只有十几 GB →21 条上传用例全被当成「存储
    空间不够」（本机硬盘大所以一直绿）。用例里余量收到 256MB / 0%；要测磁盘不够的用例自己 monkeypatch disk_status（
    test_v1020_upload 已这么做）。"""
    from poc_pharma.shared import content_upload
    monkeypatch.setattr(content_upload, "DISK_RESERVE_GB", 0.25)
    monkeypatch.setattr(content_upload, "DISK_RESERVE_PCT", 0.0)


@pytest.fixture(autouse=True)
def _reset_kefu_throttle():
    """对外客服上报/转人工按「会话 × 类别」节流：单测无 Redis 时退进程内记账——每个用例清一次，防前一个用例记过的同一会话把后
    一个用例的上报吞掉（顺序相关假红）。"""
    from poc_pharma.agents.concierge import external_gate
    external_gate.reset_throttle()
    yield
    external_gate.reset_throttle()


@pytest.fixture(autouse=True)
def _restore_context_vars():
    """用例里改过的上下文变量（当前会话 / 语种 / 计费标记…全仓五十多个），结束后全部还原。同步用例里 set 了不复位会一直留着；
    整套按固定顺序跑时常被后面的用例碰巧盖掉，分份跑就露出来了。"""
    import contextvars
    before = contextvars.copy_context()
    yield
    empty = contextvars.Context()
    for var, value in contextvars.copy_context().items():
        if var in before:
            if before[var] is not value:
                var.set(before[var])
            continue
        try:
            var.set(empty.run(var.get))      # 用例前没设过 → 回到默认值
        except LookupError:                  # 没有默认值的（第三方库内部用）不动
            continue


@pytest.fixture(autouse=True)
def _reset_operator_context():
    """发起人上下文（open_id / 网页 uid / agent）是 contextvar：同步用例里 set 了不复位，会漏到后面的用例（test_day58_rbac 之
    后单跑 test_price_batch_c 的改价预演会按「陌生人」身份裁掉毛利）。每个用例开始前清空，用例自己要身份就自己 set。"""
    from poc_pharma.shared import operator_context as oc
    oc.current_operator.set("")
    oc.current_web_uid.set("")
    oc.current_agent.set("")
    yield


@pytest.fixture(autouse=True)
def _reset_rbac_disabled(monkeypatch):
    """停用名单是进程级缓存（rbac._DISABLED），假库测试刷新一次就会留下——每个用例清空，防「上一个用例的假行把 ou_boss 记成停
    用」这种顺序相关假红。装机配的老板身份 env 也清掉（本机 .env 会渗进来）。"""
    from poc_pharma.shared import rbac
    monkeypatch.delenv("SECRETARY_OPERATOR", raising=False)
    monkeypatch.delenv("SECRETARY_BOSS_OPEN_ID", raising=False)
    rbac._DISABLED.clear()
    yield
    rbac._DISABLED.clear()


@pytest.fixture(autouse=True)
def _file_guard_memory(monkeypatch):
    """外来文件先查毒：查毒记录单测一律记进内存（不连库）；飞书 / 海外渠道的企业号兜底不去查库。没装查毒引擎是出厂常态（
    state=skipped·「未启用查毒」），各上传用例照旧；查毒专测 test_b4_virus_scan 自己装替身引擎。"""
    from poc_pharma.shared import drill_runs, file_guard, virus_scan
    drill_runs.use_memory()      # 演练记录（退订演练 / 攻防演练 / 流程试跑）同样记内存
    from poc_pharma.shared import synthetic
    synthetic._cache["demo"] = frozenset()   # 演示企业集合：别的用例的假缓存库 smembers 不分键时会串进来·每条用例清空
    monkeypatch.delenv("VIRUS_SCAN_ENGINE", raising=False)
    monkeypatch.delenv("FF_VIRUS_SCAN", raising=False)
    file_guard.use_memory()
    virus_scan.set_engine(None)
    virus_scan.reset_cache()

    async def _no_eid():
        return None
    monkeypatch.setattr(file_guard, "_instance_eid", _no_eid)
    yield
    virus_scan.set_engine(None)


@pytest.fixture(autouse=True)
def _full_code_path(monkeypatch):
    """这份源码带着社区版标记（poc_pharma/_community.py），而大多数用例测的是「配了服务方 / 收积分」那条完整路径——
    默认按完整路径跑；测社区版行为的用例自己把 edition.is_community 换成恒 True（见 test_oss_edition_1228）。"""
    from poc_pharma.shared import edition
    monkeypatch.setattr(edition, "_present", False)
