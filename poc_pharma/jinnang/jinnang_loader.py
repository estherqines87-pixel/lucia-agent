"""知识包加载器 - 3 层 YAML 合并 + Agent 角色

Phase 2 扩展
合并顺序: universal → industry → store → agent_role (可选)

【设计原则】
- 知识包（3 层）= 老板 派发的业务知识（公司级）
- 角色（1 个）= Agent 内部人设（Agent 级）
- 公司层升级影响所有 Agent
- 角色层升级只影响单个 Agent
"""

from __future__ import annotations

import copy
import os
import re
import time
from pathlib import Path
from typing import Any

import yaml

from poc_pharma.shared import content_pack
from poc_pharma.shared.content_pack import text as content_text

# 行业分身：industry → agent_role 文件前缀（让 Aria/Iris/Atlas 人设跟随行业）。药企(pharma_wholesale)不在表内=无前缀=用
# 原 sales_role/client_role/... 零变化。generic_business（默认空架子）→ generic_ 前缀=行业中性人设——新企业未识别行业前
# 绝不带医药人设（原 sales_role 等留作医药行业专用，识别到医药才回落）。可被 env JINNANG_ROLE_PREFIX 覆盖。
_ROLE_PREFIX_BY_INDUSTRY: dict[str, str] = {
    "edu_training": "edu_",
    "medaes_clinic": "medaes_",
    "generic_business": "generic_",
}

# ── 人设配置远程下发（私有化·混合远程下发）──
# 配了 SOUL_REMOTE_URL → 知识包运行时从中央人设配置服务拉，**只进进程内存、绝不落盘**，拉不到=fail-closed。
# 不配 → 读本地 YAML（我们中央/开发机的默认姿态；中央人设配置服务也走本地来下发，故绝不在中央设此 env）。
_REMOTE_CACHE: dict[tuple, dict[str, Any]] = {}
_REMOTE_TS: dict[tuple, float] = {}
_REMOTE_TTL = float(os.getenv("SOUL_REMOTE_TTL", "600"))  # 内存缓存秒数（默认 10min·此内不重拉）
# 瞬时故障时陈旧缓存最长可顶多久（默认 1h）——超了即 fail-closed，防中央失联后无限用旧人设配置。
_REMOTE_MAX_STALE = float(os.getenv("SOUL_REMOTE_MAX_STALE", "3600"))


def _verify_soul(merged: dict[str, Any], sig: str | None) -> bool:
    """防模拟中央：FF_SOUL_VERIFY=1 → 必须用内嵌 老板 公钥验过人设配置签名才接受（伪造网关没私钥签不出）。
    关（默认）→ 直接接受（向后兼容·中央/开发机不验）。验不过 → False → 上层 fail-closed。"""
    if os.getenv("FF_SOUL_VERIFY", "0") != "1":
        return True
    if not sig:
        print("[soul] 强制验签开启但下发无签名——拒收(fail-closed)")
        return False
    try:
        from poc_pharma.sovereign_bridge.signing import canonical_jinnang, verify_signature
        pub = Path(os.getenv("SOUL_VERIFY_PUBKEY", "keys/ceo_public_key.pem")).read_bytes()
        ok = verify_signature(pub, canonical_jinnang(merged), sig)
        if not ok:
            print("[soul] 人设配置签名校验失败——疑似模拟中央/被篡改，拒收(fail-closed)")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"[soul] 验签异常，拒收(fail-closed): {type(e).__name__}")
        return False


def _load_jinnang_remote(url: str, key: tuple) -> dict[str, Any]:
    """从中央人设配置服务拉知识包（只进内存）。新鲜缓存直接用；拉取失败回退陈旧缓存；都没有=fail-closed。"""
    now = time.monotonic()
    if key in _REMOTE_CACHE and (now - _REMOTE_TS.get(key, 0.0)) < _REMOTE_TTL:
        return _REMOTE_CACHE[key]
    import httpx
    universal, industry, store, agent_role = key
    params: dict[str, str] = {"universal": universal, "industry": industry, "store": store}
    if agent_role:
        params["agent_role"] = agent_role
    token = os.getenv("SOUL_TOKEN", "")
    try:
        r = httpx.get(url.rstrip("/") + "/soul", params=params,
                      headers=_central_headers(token), timeout=15.0)
        if r.status_code == 200:
            body = r.json() or {}
            merged = body.get("jinnang")
            if isinstance(merged, dict) and _verify_soul(merged, body.get("sig")):
                _REMOTE_CACHE[key] = merged
                _REMOTE_TS[key] = now
                if body.get("version") or body.get("signed_at"):   # D4：下发体带版本才登记
                    _note_version(body.get("version"), body.get("signed_at"), "remote")
                return merged
            # 200 但验签未过 = 疑似模拟中央/被篡改 → 清缓存 + fail-closed（绝不用陈旧顶）
            _evict(key)
            raise RuntimeError("人设配置下发验签未过（疑似模拟中央/被篡改）——拒绝(fail-closed)")
        if r.status_code in (401, 402, 403):
            # 明确拒发（401 撤 token / 402 停用·欠费 / 403 完整性执法）→ 清缓存 + 立即 fail-closed（402 原漏在此集合外→停用后陈旧人
            # 设配置续命最长1小时）
            _evict(key)
            raise RuntimeError(f"人设配置服务拒发(status={r.status_code})——已清缓存·拒绝(fail-closed)")
        # 其它非 200（5xx/瞬时）：限时陈旧顶着，超最大陈旧时长则 fail-closed
        return _stale_or_fail(key, now, f"status={r.status_code}")
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001 - 网络抖动：限时陈旧先顶，超时/无则 fail-closed
        return _stale_or_fail(key, now, type(e).__name__)


def _evict(key: tuple) -> None:
    _REMOTE_CACHE.pop(key, None)
    _REMOTE_TS.pop(key, None)


def _stale_or_fail(key: tuple, now: float, why: str) -> dict[str, Any]:
    """瞬时故障：陈旧缓存在 _REMOTE_MAX_STALE 内可顶；超时/无缓存 → 清掉 + fail-closed。"""
    ts = _REMOTE_TS.get(key)
    if key in _REMOTE_CACHE and ts is not None and (now - ts) < _REMOTE_MAX_STALE:
        return _REMOTE_CACHE[key]
    _evict(key)
    raise RuntimeError(f"人设配置取不到({why})且无新鲜缓存——拒绝(fail-closed)")


# ── 静态提示词投射（剥彻底）：Agent 人设 .txt + skills 提示词也不落客户盘，从中央投射进内存。──
_PROMPT_CACHE: dict[str, str] = {}
_PROMPT_TS: dict[str, float] = {}


def _prompt_stale(key: str, now: float) -> str | None:
    """5xx/网络抖动：陈旧提示词在 _REMOTE_MAX_STALE 内可顶；超时/无 → 清掉返 None（上层 fail-closed）。与配置下发
    _stale_or_fail 同口径，堵"中央长期失联仍无限期用旧提示词"的一致性缺口。"""
    ts = _PROMPT_TS.get(key)
    if key in _PROMPT_CACHE and ts is not None and (now - ts) < _REMOTE_MAX_STALE:
        return _PROMPT_CACHE[key]
    _PROMPT_CACHE.pop(key, None)
    _PROMPT_TS.pop(key, None)
    return None


def _verify_prompt(text: str, sig: str | None) -> bool:
    """提示词验签（防模拟中央注入恶意人设）：与人设配置同机制·FF_SOUL_VERIFY 控·关则接受。"""
    if os.getenv("FF_SOUL_VERIFY", "0") != "1":
        return True
    if not sig:
        print("[prompt] 强制验签开但下发无签名——拒收(fail-closed)")
        return False
    try:
        from poc_pharma.sovereign_bridge.signing import verify_signature
        pub = Path(os.getenv("SOUL_VERIFY_PUBKEY", "keys/ceo_public_key.pem")).read_bytes()
        return verify_signature(pub, text, sig)
    except Exception as e:  # noqa: BLE001
        print(f"[prompt] 验签异常，拒收(fail-closed): {type(e).__name__}")
        return False


def _community_personas() -> Any:
    """社区版示例人设模块；不该用时 None（调用方照旧拒绝启动）。

    三个条件同时满足才给：没配中央（SOUL_REMOTE_URL）、商业内容包不在、社区版内容包在。商业镜像里没有社区版内容包
    （Dockerfile 剥离段 + .dockerignore），且商业内容包一直在 → 客户机取不到人设时绝不会拿示例人设顶上。"""
    from poc_pharma.shared import edition
    if (os.getenv("SOUL_REMOTE_URL") and not edition.is_community()) or not content_pack.is_community():
        return None
    return content_pack.module("personas")


def _community_jinnang(sample: Any, agent_role: str | None, names: tuple[str, str, str]) -> dict[str, Any]:
    """社区版：示例通用层 + 示例角色（形状与 load_jinnang 相同）。"""
    merged = copy.deepcopy(dict(sample.BASE))
    layers = ["community"]
    if agent_role:
        role = sample.ROLES.get(_guard_scope(agent_role, "agent_role"))
        if role is None:
            raise FileNotFoundError(f"Agent role not found in community content: {agent_role}")
        merged = _deep_merge(merged, copy.deepcopy(dict(role)))
        layers.append(f"agent_role:{agent_role}")
    merged["_meta"] = {"universal": names[0], "industry": names[1], "store": names[2],
                       "agent_role": agent_role, "layers_merged": layers}
    return merged


def load_static_prompt(local_path: Path, key: str) -> str:
    """加载 Agent 静态提示词/技能文本：

    - 本地有（中央/开发机·未剥离）→ 直接读文件，**零行为变化**。
    - 本地无（客户端已剥离）→ 从中央 `/agent-prompt?key=` 投射进内存（复用 SOUL_REMOTE_URL+实例令牌+验签）。
    - 拉不到 → fail-closed 抛（Agent 建不出 prompt=空壳·和人设配置拉不到一致，断授权即失能）。
    - 社区版（只有示例内容包·见 _community_personas）且没配中央 → 用示例人设。
    """
    if local_path.exists():
        return local_path.read_text(encoding="utf-8")
    sample = _community_personas()
    if sample is not None:
        if key not in sample.STATIC:
            raise RuntimeError(f"社区版示例人设里没有[{key}]——无法加载(fail-closed)")
        return str(sample.STATIC[key])
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版不连中央（ANTHROPIC_BASE_URL 是用户自己的地址，也不能拿去要人设）
        raise RuntimeError(f"提示词[{key}]本地没有——社区版不从中央取(fail-closed)")
    url = os.getenv("SOUL_REMOTE_URL") or os.getenv("ANTHROPIC_BASE_URL") or ""
    if not url:
        raise RuntimeError(f"提示词[{key}]本地无且无 SOUL_REMOTE_URL——无法投射(fail-closed)")
    now = time.monotonic()
    if key in _PROMPT_CACHE and (now - _PROMPT_TS.get(key, 0.0)) < _REMOTE_TTL:
        return _PROMPT_CACHE[key]
    import httpx
    token = os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or ""
    try:
        r = httpx.get(url.rstrip("/") + "/agent-prompt", params={"key": key},
                      headers=_central_headers(token), timeout=15.0)
        if r.status_code == 200:
            body = r.json() or {}
            text = body.get("prompt")
            if isinstance(text, str) and text and _verify_prompt(text, body.get("sig")):
                _PROMPT_CACHE[key] = text
                _PROMPT_TS[key] = now
                return text
            _PROMPT_CACHE.pop(key, None)
            raise RuntimeError(f"提示词[{key}]下发验签未过/空——拒绝(fail-closed)")
        if r.status_code in (401, 402, 403):
            _PROMPT_CACHE.pop(key, None)
            _PROMPT_TS.pop(key, None)
            raise RuntimeError(f"中央拒发提示词[{key}](status={r.status_code})——fail-closed")
        stale = _prompt_stale(key, now)     # 5xx/瞬时：限时陈旧顶（超 _REMOTE_MAX_STALE 即 fail-closed）
        if stale is not None:
            return stale
        raise RuntimeError(f"提示词[{key}]取不到(status={r.status_code})——fail-closed")
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001 网络抖动：限时陈旧先顶，否则 fail-closed
        stale = _prompt_stale(key, now)
        if stale is not None:
            return stale
        raise RuntimeError(f"提示词[{key}]投射失败({type(e).__name__})——fail-closed") from None


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """深度合并 2 个 dict

    override 中的字段覆盖 base 中的同名字段
    嵌套 dict 也会递归合并
    list 直接替换（不合并）
    """
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _load_yaml(path: Path) -> dict[str, Any]:
    """加载单个 YAML 文件"""
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"YAML must be a dict: {path}")
    return data


_SCOPE_RE = re.compile(r"[A-Za-z0-9_-]+")


def _guard_scope(name: str, layer: str) -> str:
    """知识包/角色 scope 名穿越守卫（单一咽喉·防跨企业人设配置/任意 yaml 读取）。

    中央 /soul 的 agent_role（及空行业分支的 store）由客户端完全控制且直接拼进服务端文件路径——
    `agent_role=../jinnang/store/ent_5` 可读到【别家企业】的企业专属配置 yaml（eid 自增可枚举=扒光同中央所有企业企业专
    属配置）。此处正向白名单只放行知识包文件名合法字符[A-Za-z0-9_-]，任何 `/ \\ . ..` 或其它字符一律拒（当未知 scope→
    上层 404）。合法 scope（generic_base/pharma_wholesale/sales_role/ent_5 等）全部匹配，零误伤。"""
    if not name or not _SCOPE_RE.fullmatch(name):
        raise FileNotFoundError(f"illegal {layer} scope: {name!r}")
    return name


def load_jinnang(
    universal_name: str | None = None,
    industry_name: str | None = None,
    store_name: str | None = None,
    agent_role: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """加载 3 层知识包 + 可选的 Agent 角色

    Args:
        universal_name: 通用层文件名（不含 .yaml）；None→env JINNANG_UNIVERSAL→"generic_base"
        industry_name: 行业层文件名；None→env JINNANG_INDUSTRY→"generic_business"
        store_name: 单店层文件名；None→env JINNANG_STORE→"generic_demo"
        agent_role: Agent 角色文件名（可选，如 "sales_role"）
        base_dir: 知识包根目录（默认 poc_pharma/jinnang/）

    Returns:
        合并后的完整配置（知识包 + 角色）

    行业分身：三层文件名默认从 env 解析——一处改，6 个 Agent 的调用（都传默认）自动跟随。私有化单实例只需在 .env 配
    JINNANG_INDUSTRY=edu_training 等即换行业皮，无需改任何 agent 代码。价格红线正交：换行业不碰价格逻辑（
    rx_filter/rx_categories 不动）。
    """
    # 行业分身：未显式指定 → 读 env。（老板「每个企业都不一样」）：默认从药企改为【通用中性包】——医药降级为行业包之一，只有
    # 真药企（env 指定/中央按企业行业下发）才拿 pharma。投射客户端实际用哪套由中央 /soul 按企业权威覆盖，这里是本地兜底默认。
    universal_name = universal_name or os.getenv("JINNANG_UNIVERSAL", "generic_base")
    industry_name = industry_name or os.getenv("JINNANG_INDUSTRY", "generic_business")
    store_name = store_name or os.getenv("JINNANG_STORE", "generic_demo")
    # 人设配置远程下发：配了 SOUL_REMOTE_URL 且未显式指定本地 base_dir → 从中央拉（只进内存）。
    # 显式传 base_dir（如中央人设配置服务自己下发时）强制走本地，避免自我递归。
    from poc_pharma.shared import edition
    _remote = None if edition.is_community() else os.getenv("SOUL_REMOTE_URL")
    if _remote and base_dir is None:
        return _load_jinnang_remote(_remote, (universal_name, industry_name, store_name, agent_role))

    if base_dir is None:
        base_dir = Path(__file__).parent
        # 社区版：没有自己写的通用层文件时用示例人设；自己写了 universal/*.yaml 就照常读文件
        if not any((base_dir / "universal").glob("*.yaml")):
            sample = _community_personas()
            if sample is not None:
                return _community_jinnang(sample, agent_role, (universal_name, industry_name, store_name))

    # 1. 加载通用层
    # 穿越守卫：三层 scope 名先过白名单再拼路径，杜绝 ../ 读别家企业/任意 yaml
    universal_path = base_dir / "universal" / f"{_guard_scope(universal_name, 'universal')}.yaml"
    merged = _load_yaml(universal_path)

    # 2. 加载行业层 + 深度合并
    industry_path = base_dir / "industry" / f"{_guard_scope(industry_name, 'industry')}.yaml"
    industry_data = _load_yaml(industry_path)
    merged = _deep_merge(merged, industry_data)

    # 3. 加载单店层 + 深度合并
    store_path = base_dir / "store" / f"{_guard_scope(store_name, 'store')}.yaml"
    store_data = _load_yaml(store_path)
    merged = _deep_merge(merged, store_data)

    layers_merged = ["universal", "industry", "store"]

    # 4. 加载 Agent 角色层（可选 - 扩展）
    # 行业分身：角色层(第4层)也要跟随行业，否则 edu/医美 实例的 Aria/Iris/Atlas仍自报「医药销售助理·不卖处方药」。按行业前
    # 缀优先找 {prefix}{role}.yaml，缺则回退通用 role。前缀来源：env JINNANG_ROLE_PREFIX 优先，否则按 industry 派生；药企默
    # 认无前缀=用原文件零变化。
    if agent_role:
        roles_dir = base_dir.parent / "agent_roles"
        # 穿越守卫：agent_role 由 /soul 客户端完全控制，先过白名单再拼路径——`../jinnang/store/ent_5` 之类一律拒（读别家企业企业
        # 专属配置）。
        agent_role = _guard_scope(agent_role, "agent_role")
        prefix = os.getenv("JINNANG_ROLE_PREFIX", "") or _ROLE_PREFIX_BY_INDUSTRY.get(industry_name, "")
        candidates = ([f"{prefix}{agent_role}"] if prefix else []) + [agent_role]
        role_path = next((roles_dir / f"{c}.yaml" for c in candidates
                          if (roles_dir / f"{c}.yaml").exists()), None)
        if role_path is None:
            raise FileNotFoundError(
                f"Agent role file not found: {roles_dir / (agent_role + '.yaml')}"
            )
        role_data = _load_yaml(role_path)
        merged = _deep_merge(merged, role_data)
        layers_merged.append(f"agent_role:{role_path.stem}")

    # 5. 记录合并元信息
    merged["_meta"] = {
        "universal": universal_name,
        "industry": industry_name,
        "store": store_name,
        "agent_role": agent_role,
        "layers_merged": layers_merged,
    }

    return merged


def build_system_prompt(jinnang: dict[str, Any]) -> str:
    """从知识包 + 角色生成 Agent 的 system prompt 片段

    扩展加入 Agent 角色信息
    加入 compliance_rules 通用合规铁律（防幻觉，所有 Agent 继承）
    """
    lines: list[str] = []

    # ===== Agent 角色（如果有）=====
    persona = jinnang.get("persona", {})
    agent_name = jinnang.get("agent_name", "")
    if agent_name:
        lines.append(f"【你是谁】{agent_name}")

    persona_name = persona.get("name", "")
    if persona_name:
        lines.append(f"姓名: {persona_name}")

    experience = persona.get("experience", "")
    if experience:
        lines.append(f"经验: {experience}")

    personality = persona.get("personality", "")
    if personality:
        lines.append(f"性格: {personality}")

    tone = persona.get("tone", "")
    if tone:
        lines.append(f"口气: {tone}")

    # ===== 公司信息（知识包）=====
    brand = jinnang.get("brand", {})
    if brand:
        lines.append(f"\n【企业】{brand.get('company_name', '')}")
        if brand.get("slogan"):
            lines.append(f"口号: {brand['slogan']}")

    # ===== 行业（知识包）=====
    industry = persona.get("industry", "")
    if industry:
        lines.append(f"行业: {industry}")

    # ===== 合规边界（知识包）=====
    compliance = jinnang.get("compliance", {})
    if compliance.get("prohibit_diagnosis"):
        lines.append(content_text("persona.rule_no_diagnosis"))
    if compliance.get("prohibit_prescription"):
        lines.append(content_text("persona.rule_no_prescription"))
    if compliance.get("prohibit_health_exaggeration"):
        lines.append(content_text("persona.rule_no_exaggeration"))
    # 行业分身：各行业 yaml 可用 compliance.notes 列出本行业合规红线（教育/医美等）；药企继续走上面的布尔键=渲染零变化。这
    # 里纯追加，不改任何既有行为。
    for _note in (compliance.get("notes") or []):
        lines.append(f"【合规】{_note}")

    # ===== 团队经验沉淀（#153 越聊越懂·中央注入才有此键）=====
    # 纯追加：还没有确认过的沉淀 → /soul 不带 team_experience → 这里空 → 提示词与基线完全一致。
    team_exp = jinnang.get("team_experience", [])
    if team_exp:
        lines.append(content_text("persona.head_experience"))
        for _e in team_exp[:50]:
            lines.append(f"  - {_e}")

    # ===== 禁止话题（知识包 + 角色）=====
    forbidden = jinnang.get("forbidden_topics", [])
    if forbidden:
        lines.append(f"\n【禁止话题】{', '.join(forbidden)}")

    forbidden_role = jinnang.get("forbidden_for_role", [])
    if forbidden_role:
        lines.append(f"【角色边界】{', '.join(forbidden_role)}")

    # ===== 思考方式（角色）=====
    thinking = jinnang.get("thinking_pattern", [])
    if thinking:
        lines.append(f"\n【思考方式】")
        for t in thinking:
            lines.append(f"  - {t}")

    # ===== 理解与思考准则（thinking_principles，所有 Agent 继承 - U型思考）=====
    # 软行为引导：像人一样领会碎片化/口语/错别字/简写的真实意图，先理解本质再行动。
    principles = jinnang.get("thinking_principles", [])
    if principles:
        lines.append(content_text("persona.head_principles"))
        for p in principles:
            lines.append(f"- {p}")

    # ===== 遇到问题的处理准则（老板#9·所有 Agent 恒继承·不依赖 yaml）=====
    # 「只要出现问题就想办法解决，自己确实解决不了的，如实向老板确认，绝不假装搞定/编造糊弄」。
    # 准则原文在内容包 persona.when_stuck_rules（商业版仍是压缩编码存放·运行时解码），**不搬云**：
    # 配置下发失败时「恒继承」依旧生效。
    lines.append(content_text("persona.head_when_stuck"))
    for _rule in content_text("persona.when_stuck_rules").splitlines():
        lines.append(_rule)

    # ===== 通用合规铁律（compliance_rules，所有 Agent 继承 - 防幻觉）=====
    rules = jinnang.get("compliance_rules", [])
    if rules:
        lines.append(content_text("persona.head_compliance"))
        for r in rules:
            lines.append(f"- {r}")

    return "\n".join(lines)



# ==================== 签名校验加载（生产期，第13条宪法）====================

class SignatureVerificationError(Exception):
    """知识包签名校验失败 - 拒绝加载（防本地篡改）"""
    pass


def load_signed_jinnang(
    payload: dict[str, Any],
    public_key_pem: bytes,
    agent_role: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """从签名 payload 加载知识包（生产期使用）

    Args:
        payload: 来自 JinnangProvider 的载荷 (dict 形式)，含:
            - universal_yaml / industry_yaml / store_yaml
            - signature / signed_at / version
        public_key_pem: 老板 公钥 PEM 字节
        agent_role: 可选 Agent 角色
        base_dir: 兼容老接口

    Returns:
        合并后的知识包（同 load_jinnang）

    Raises:
        SignatureVerificationError: 签名无效 → 知识包被篡改 → 拒绝加载
    """
    from poc_pharma.sovereign_bridge.signing import (
        verify_signature,
        make_signed_content,
    )

    universal_yaml = payload["universal_yaml"]
    industry_yaml = payload["industry_yaml"]
    store_yaml = payload["store_yaml"]
    signature = payload["signature"]
    signed_at = payload["signed_at"]
    version = payload["version"]

    # 1. 验证签名（核心 - 第13条宪法）
    content = make_signed_content(universal_yaml, industry_yaml, store_yaml, version, signed_at)
    if not verify_signature(public_key_pem, content, signature):
        raise SignatureVerificationError(
            f"知识包签名验证失败！version={version} - 可能本地被篡改或非老板签发"
        )

    # 2. 签名通过 → 合并 3 层 YAML（同 load_jinnang 逻辑）
    universal_data = yaml.safe_load(universal_yaml)
    industry_data = yaml.safe_load(industry_yaml)
    store_data = yaml.safe_load(store_yaml)

    if not all(isinstance(d, dict) for d in [universal_data, industry_data, store_data]):
        raise ValueError("知识包 YAML 必须是 dict 类型")

    merged = _deep_merge(universal_data, industry_data)
    merged = _deep_merge(merged, store_data)
    layers_merged = ["universal", "industry", "store"]

    # 3. Agent 角色（可选）
    if agent_role:
        if base_dir is None:
            base_dir = Path(__file__).parent
        agent_role_path = base_dir.parent / "agent_roles" / f"{agent_role}.yaml"
        if agent_role_path.exists():
            role_data = _load_yaml(agent_role_path)
            merged = _deep_merge(merged, role_data)
            layers_merged.append(f"agent_role:{agent_role}")
        else:
            raise FileNotFoundError(f"Agent role file not found: {agent_role_path}")

    # 4. 记录元信息（含签名信息）
    merged["_meta"] = {
        "version": version,
        "signed_at": signed_at,
        "signature_verified": True,
        "agent_role": agent_role,
        "layers_merged": layers_merged,
        "source": "signed_payload",
    }
    _note_version(version, signed_at, "signed_payload")   # D4：只读登记，验签已过才记
    return merged


# ── 提示词/知识包版本可观测（时间戳·只读，不碰验签、不碰内容）────────
_VERSION_INFO: dict[str, str] = {}


def _note_version(version: Any, signed_at: Any, source: str) -> None:
    """登记「当前进程最近一次加载的知识包版本」；任何异常静默（不影响加载）。"""
    try:
        _VERSION_INFO.update({"version": str(version or ""), "signed_at": str(signed_at or ""),
                              "source": source})
    except Exception:  # noqa: BLE001
        pass


def jinnang_version_info() -> dict[str, Any]:
    """{"version", "signed_at", "age_days", "source"}——给 /debug-config 看「用的是哪版、签于何时」。

    没走过签名加载（本地 YAML/远程下发不带版本）→ version/signed_at 空串、age_days None、
    source "unknown"：诚实留空，绝不编版本号。
    """
    v = _VERSION_INFO.get("version", "")
    s = _VERSION_INFO.get("signed_at", "")
    age: int | None = None
    if s:
        try:
            from datetime import datetime as _dt

            from poc_pharma.shared.clock import days_ago
            age = days_ago(_dt.fromisoformat(s.replace("Z", "+00:00")))
        except Exception:  # noqa: BLE001 时间串格式不认 → 只给不算
            age = None
    return {"version": v, "signed_at": s, "age_days": age,
            "source": _VERSION_INFO.get("source", "unknown")}

def _central_headers(token: str) -> dict:
    """实例→中央标准头(令牌+可选 CF Access 服务令牌·CF 边缘加严客户端半场)。"""
    from poc_pharma.shared.central_headers import instance_headers
    return instance_headers(token)
