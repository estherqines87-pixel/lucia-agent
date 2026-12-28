"""能力 9: 企业视觉物料生成（海报 / 长图 / 图片版企业PPT / 招商 / 路演BP）。

来源 Skill：enterprise-visual-ppt-poster（GPT-Image-2 整页图文生成），
已落进 repo：poc_pharma/skills/enterprise-visual-ppt-poster/。
真正出图脚本：该 skill 的 出图脚本（社区版不含，需自行提供）（懒加载 openai，按 slides spec 出图）。

链路：Claude 给企业信息 + 各页要点 → 本能力按 prompt-patterns 拼 slides.json
→ 调脚本 main() 出图（PPTX + 海报 + 联系单）。未配 OPENAI_API_KEY 时自动降级 dry-run
（只产 spec、不崩），配置后一键真出图。

【价格红线·处方药绝不泄价 —— 代码前移说明】
GPT-Image-2 是把文字「烤进」PNG，shared/rx_filter.filter_rx_price（只查文本回复）
抓不到图里的价格。所以本价格红线在【spec 构建层】用代码拦单价——代码兜底，不交给提示词。
（不改受保护的 shared/rx_filter.py：此处自带等价正则，rx_filter._PRICE_PATTERNS 为唯一权威，
本副本与其保持语义一致。）
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

# skill 落地路径 + 出图脚本（parents[3] = poc_pharma）
_SKILL_DIR = Path(__file__).resolve().parents[3] / "skills" / "enterprise-visual-ppt-poster"
_SCRIPT_PATH = _SKILL_DIR / "scripts" / "generate_image_ppt.py"

# 输出类型 → (中文标签, 默认尺寸)。海报竖图，PPT/招商/BP 走 16:9。
_OUTPUT_TYPES: dict[str, tuple[str, str]] = {
    "poster": ("企业海报", "1024x1536"),
    "long_poster": ("企业长图", "1024x1536"),
    "company_ppt": ("图片版企业介绍PPT", "1536x864"),
    "zhaoshang_deck": ("招商加盟PPT", "1536x864"),
    "investor_bp": ("投资路演BP", "1536x864"),
}

# 每次出图的硬上限页数：GPT-Image-2 每张 30~60s，封顶页数=封顶等待，避免一单跑太久。
# Claude 传再多页也截到这个数（截断会在 note 里说明）。
_MAX_SLIDES = 6

# 不传 slides 时按输出类型给默认骨架（标题来自 SKILL 的 Output Router）。
# 默认页数已调小提速（图片版企业PPT 5 页；招商/路演 6 页），需要更全可在请求里显式给 slides。
_SKELETONS: dict[str, list[str]] = {
    "poster": ["企业定位"],
    "long_poster": ["企业承诺", "客户痛点", "解决方案", "案例与数据", "联系方式"],
    "company_ppt": ["企业定位", "核心能力", "解决方案", "资质与案例", "联系我们"],
    "zhaoshang_deck": ["封面", "市场机会", "产品方案", "商业模式", "合作模式", "联系我们"],
    "investor_bp": ["封面", "投资逻辑", "产品平台", "商业模式", "增长路线", "团队"],
}

# 价格红线·单价正则（语义对齐 shared/rx_filter._PRICE_PATTERNS）。
# 单价标签：任何输出类型都拦——企业视觉物料里出现「产品单价」即价格红线信号，绝不放行。
_UNIT_PRICE_LABEL = re.compile(
    r"(出厂价|批发价|零售价|协议价|VIP\s*价|单价)\s*[:：]?\s*[¥￥]?\s*\d+(?:[.,]\d+)?"
)
# 货币金额：¥/￥/元。非 BP 类一律拦（海报/PPT/招商不该带价）；
# 路演BP 放行 ¥/元 大数（财务故事是正当用途），但上面的单价标签在 BP 仍拦。
_MONEY = re.compile(r"(?:[¥￥]\s*\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s*元)")


def _redact_prices(text: str, *, allow_money: bool) -> tuple[str, bool]:
    """价格红线代码兜底：抹掉视觉文本里的产品单价。返回 (处理后文本, 是否抹过)。

    allow_money=True（路演BP）：放行 ¥/元 财务大数，但单价标签仍抹。
    allow_money=False（海报/PPT/招商）：单价标签 + ¥/元 金额全抹。
    """
    if not text:
        return text, False
    hit = False

    def _label_sub(m: re.Match[str]) -> str:
        nonlocal hit
        hit = True
        return f"{m.group(1)}详询"

    out = _UNIT_PRICE_LABEL.sub(_label_sub, text)
    if not allow_money:

        def _money_sub(_m: re.Match[str]) -> str:
            nonlocal hit
            hit = True
            return "详询"

        out = _MONEY.sub(_money_sub, out)
    return out, hit


def _default_skeleton(output_type: str, positioning: str) -> list[dict[str, Any]]:
    titles = _SKELETONS.get(output_type, ["企业定位"])
    briefs: list[dict[str, Any]] = []
    for i, t in enumerate(titles):
        pts = [positioning] if (i == 0 and positioning) else []
        briefs.append({"title": t, "points": pts})
    return briefs


def _build_slide_prompt(
    company: str, title: str, points: list[str], style: str, size: str
) -> str:
    """按 references/prompt-patterns.md 的范式拼整页 prompt（短中文、强可读）。"""
    try:
        w, h = (int(x) for x in size.lower().split("x", 1))
        portrait = h > w
    except Exception:  # noqa: BLE001 - 尺寸异常退化为横版
        portrait = False
    frame = "premium vertical enterprise poster" if portrait else "16:9 premium enterprise presentation slide"
    labels = "".join(f"「{p}」" for p in points if p)
    exact = f"「{title}」{labels}" if title else labels
    return (
        f"{frame}, full-slide image with native Chinese text.\n"
        f"Company: {company}.\n"
        f"Slide title: {title}.\n"
        f"Exact Chinese text: {exact}.\n"
        f"Visual: industry-appropriate professional scene, coherent brand system.\n"
        f"Style: {style}, professional, print quality.\n"
        f"Requirements: readable Chinese headings, short labels, big numbers, "
        f"no watermark, no random letters, no fake QR, no fake certificates, no clutter."
    )


def _load_generator() -> Any:
    """按文件路径加载 skill 的出图脚本模块（无需把 skills 做成包）。"""
    spec = importlib.util.spec_from_file_location("enterprise_image_ppt", _SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载出图脚本: {_SCRIPT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_generator(spec_path: Path, out_dir: Path, dry_run: bool) -> None:
    """阻塞调用 skill 脚本 main()。失败抛 SystemExit（die）/异常，由上层兜住。"""
    gen = _load_generator()
    argv = ["--spec", str(spec_path), "--out-dir", str(out_dir)]
    if dry_run:
        argv.append("--dry-run")
    gen.main(argv)


# 后台出图任务句柄（持引用防 GC；完成即丢弃）
_BG_TASKS: set[Any] = set()

# 台账链接（与 sales 提示词一致；后台推送时直接带上，老板可点开）。改**函数式现读**——原来是 import 时求值的模块常量，客
# 户「先启动后配飞书」场景下恒空 → 蓝链失效到重启。
def _ledger_link() -> str:
    # 中央多租户·托管企业：这家的物料不写进台账（台账在中央自家飞书）→ 不说「已记入」
    if not _ws.links_allowed():
        return "📊 本企业没有接入飞书台账，这次没有记台账。"
    return f"📊 已自动记入飞书[企业视觉物料台账]({_ws.table_url('enterprise_visual')})"


def _sales_feishu() -> Any:
    """构建 Aria 自己 bot 身份（FEISHU_SALES_APP_ID）的飞书消息器——与 main 发文本一致，
    文件从同一个 Aria 头像发出；未配 sales app 回退默认 FEISHU_APP_ID。返回 FeishuMessages。"""
    from poc_pharma.feishu.client import FeishuClient
    from poc_pharma.feishu.messages import FeishuMessages

    fc = FeishuClient(
        app_id=os.getenv("FEISHU_SALES_APP_ID") or os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_SALES_APP_SECRET") or os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )
    return FeishuMessages(fc)


async def _send_text_safe(chat_id: str, text: str) -> None:
    """只发文本（失败仅记录，不抛）。"""
    try:
        await _sales_feishu().send_text(chat_id, text)
    except Exception as e:  # noqa: BLE001
        print(f"[企业视觉物料] 文本推送失败: {e}")


async def _generate_and_deliver(
    spec_path: Path,
    out_dir: Path,
    *,
    feishu_chat_id: str,
    output_type: str,
    company_name: str,
    label: str,
    slides_count: int,
    redacted: bool,
    slide_size: str = "1536x864",
) -> None:
    """后台：真出图(可数分钟) → 推送飞书 → 记台账。脱离回复链路，不受 90s deadline 约束。"""
    try:
        # 硬上限 15 分钟，防 API 卡死成僵尸任务
        await asyncio.wait_for(
            asyncio.to_thread(_run_generator, spec_path, out_dir, False), timeout=900
        )
    except (Exception, SystemExit) as e:  # noqa: BLE001 - 含脚本 die()；出图失败要告知会话，不静默
        await _send_text_safe(
            feishu_chat_id,
            f"⚠️ {label}生成失败了：{e}\n请稍后再试，或换个说法~ —— 销售助理 Aria",
        )
        return

    # 出图成功（gpt-image-2 真出图·非 dry-run）→ 按 token 扣积分(与 LLM 同口径)。skill 脚本拿不到 usage → record_image 按
    # size/quality×slides 估算图像 token。best-effort。
    try:
        from poc_pharma.shared import usage_tracker
        usage_tracker.record_image("sales", count=slides_count, size=slide_size, quality="medium")
    except Exception:  # noqa: BLE001 - 计费失败绝不影响出图交付
        pass

    # 交付物按类型选：海报/长图的天然交付物是【图片本身】(正确比例)，直接发 PNG；
    # 企业PPT/招商/路演发 PPTX(create_pptx 已按图比例排版，不拉伸)。
    pptx = next(iter(sorted(out_dir.glob("*.pptx"))), None)
    pngs = sorted((out_dir / "slides").glob("*.png"))
    if output_type in ("poster", "long_poster"):
        files = [str(p) for p in pngs]
    else:
        files = [str(pptx)] if pptx else [str(p) for p in pngs]

    # 先发文件（逐个独立兜底：缺发文件权限等不拖垮整体），统计成功数
    sent = 0
    try:
        msg = _sales_feishu()
        for f in files:
            try:
                await msg.send_file(feishu_chat_id, f, Path(f).name)
                sent += 1
            except Exception as e:  # noqa: BLE001
                print(f"[企业视觉物料] 文件推送失败({Path(f).name}): {e}")
    except Exception as e:  # noqa: BLE001
        print(f"[企业视觉物料] 建飞书会话失败: {e}")

    # 再按真实结果发文本（没发成附件就如实说，不误导"见附件"）
    if sent:
        attach_line = "📎 成品文件见下方附件。"
    else:
        attach_line = "📎 文件已生成；机器人暂未开通『发送文件』权限，未能直接发出（管理员开通后即可自动送达）。"
    text = (
        f"✅ {label}已生成完成（{slides_count} 页）。\n"
        + attach_line + "\n"
        + ("⚠️ 注意：物料中如涉受管制/敏感品类价格已被合规过滤。\n" if redacted else "")
        + _ledger_link()
        + "\n—— 销售助理 Aria"
    )
    await _send_text_safe(feishu_chat_id, text)

    # 出图完成 → 主动冒给 WorkBuddy 秘书（team→老板）。best-effort·绝不阻断。中央多租户：带上发起这次出图的那家企业（后台任
    # 务继承了请求上下文），原来不带 → 整条丢掉。
    try:
        from poc_pharma.shared import tenant
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(f"Aria 已出好{label}（{slides_count}页）：{company_name}", "Aria",
                               **await tenant.request_eid_kw())
    except Exception:  # noqa: BLE001
        pass

    try:
        from poc_pharma.agents.sales.capabilities.enterprise_visual_to_bitable import (
            record_enterprise_visual_to_bitable,
        )

        await record_enterprise_visual_to_bitable(
            company_name=company_name,
            output_type=label,
            slides_count=slides_count,
            redacted_price=redacted,
            asset_path=files[0] if files else (str(pptx) if pptx else None),
        )
    except Exception as e:  # noqa: BLE001
        print(f"[企业视觉物料台账] 记录失败（不影响主体）: {e}")


async def generate_enterprise_visual(
    output_type: str,
    company_name: str,
    positioning: str = "",
    slides: list[dict[str, Any]] | None = None,
    style: str = "专业可信、科技健康、蓝白金配色",
    theme: str | None = None,
    output_dir: Path | None = None,
    feishu_chat_id: str | None = None,
) -> dict[str, Any]:
    """生成企业视觉物料（海报/长图/图片版企业PPT/招商/路演BP）。

    Args:
        output_type: poster / long_poster / company_ppt / zhaoshang_deck / investor_bp
        company_name: 企业名称
        positioning: 企业一句话定位 / 核心主张
        slides: [{title, points:[...]}, ...]；不传则按 output_type 用默认骨架
        style: 视觉气质
        theme: 配色/风格方向（默认同 style）
        feishu_chat_id: 飞书会话 ID；有 key 且传了它 → 后台异步出图(几分钟)，秒回，
            完成后自动把文件推回该会话(避免卡爆回复 deadline)。无它则同步(直连API/测试)。

    Returns:
        飞书异步：{"status":"generating_async","note",...}（文件后台推送）
        直连同步真出图：{"pptx_path","contact_sheet_path","slides_count",...}
        未配 key：{"status":"spec_built","spec_file",...}
        出错：{"error",...}
    """
    if output_type not in _OUTPUT_TYPES:
        return {"error": f"未知输出类型: {output_type}，可选: {', '.join(_OUTPUT_TYPES)}"}
    label, size = _OUTPUT_TYPES[output_type]
    allow_money = output_type == "investor_bp"

    # 价格红线：公司名/定位/每页标题与要点全过单价兜底（代码层，骗不过）
    redacted = False
    company_name, r = _redact_prices(company_name, allow_money=allow_money)
    redacted |= r
    positioning, r = _redact_prices(positioning, allow_money=allow_money)
    redacted |= r

    briefs = slides if slides else _default_skeleton(output_type, positioning)
    clean: list[dict[str, Any]] = []
    for s in briefs:
        title, r = _redact_prices(str(s.get("title", "")).strip(), allow_money=allow_money)
        redacted |= r
        pts: list[str] = []
        for p in s.get("points") or []:
            pc, r = _redact_prices(str(p).strip(), allow_money=allow_money)
            redacted |= r
            if pc:
                pts.append(pc)
        clean.append({"title": title, "points": pts})

    if not clean:
        return {"error": "缺少幻灯片内容"}

    # 硬上限提速：超出 _MAX_SLIDES 的页截掉（出图慢，封顶等待时间）
    truncated = len(clean) > _MAX_SLIDES
    if truncated:
        clean = clean[:_MAX_SLIDES]

    spec_slides: list[dict[str, Any]] = []
    for idx, b in enumerate(clean, 1):
        page_title = b["title"] or label
        spec_slides.append(
            {
                "id": f"{idx:02d}",
                "title": page_title,
                "prompt": _build_slide_prompt(company_name, page_title, b["points"], style, size),
                "out": f"slide-{idx:02d}.png",
            }
        )

    spec = {
        "deck_title": f"{company_name}-{label}",
        "theme": theme or style,
        "api": {"model": "gpt-image-2", "size": size, "quality": "medium"},
        "slides": spec_slides,
    }

    output_dir = output_dir or (_writable_output_dir() / "enterprise_visual")   # 不可写自动回落 /tmp
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = (company_name or "enterprise").replace("/", "_").replace(" ", "")
    out_dir = output_dir / f"{safe}_{output_type}_{timestamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    spec_path = out_dir / "spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    from poc_pharma.shared import model_registry
    has_key = model_registry.image_available()      # 生图钥匙（自己的变量，没写时沿用原来共用的那一把）

    # 长任务异步分流：有 key + 有飞书会话 → 后台出图(几分钟)，秒回"正在生成"，
    # 避免卡爆回复 deadline(90s) 触发"没接住"兜底。完成后由后台推送文件 + 记台账。
    if has_key and feishu_chat_id:
        task = asyncio.create_task(
            _generate_and_deliver(
                spec_path,
                out_dir,
                feishu_chat_id=feishu_chat_id,
                output_type=output_type,
                company_name=company_name,
                label=label,
                slides_count=len(spec_slides),
                redacted=redacted,
                slide_size=size,
            )
        )
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
        note = (
            f"已开始在后台生成{label}（{len(spec_slides)}页），用 GPT-Image-2 整页出图约需几分钟。"
            "完成后会自动把成品文件发到本会话，请稍候，不用重复发。"
        )
        if truncated:
            note += f"（为提速，本次按上限取前 {_MAX_SLIDES} 页）"
        return {
            "status": "generating_async",
            "output_type": label,
            "company_name": company_name,
            "slides_count": len(spec_slides),
            "redacted_price": redacted,
            "note": note,
        }

    try:
        # 没 key → dry-run（只产 spec，不触网）；有 key 但无会话(直连API/测试) → 同步真出图
        await asyncio.to_thread(_run_generator, spec_path, out_dir, not has_key)
    except SystemExit as e:  # 脚本 die() 走这里（缺包/缺图等）
        return {"error": f"出图失败: {e}", "spec_file": str(spec_path), "redacted_price": redacted}
    except Exception as e:  # noqa: BLE001 - 出图失败不拖垮 Agent
        return {"error": f"出图异常: {e}", "spec_file": str(spec_path), "redacted_price": redacted}

    # 同步真出图(has_key·非 dry-run)成功 → 按 token 扣积分(估算)。dry-run(无 key)只产 spec、不计费。
    if has_key:
        try:
            from poc_pharma.shared import usage_tracker
            usage_tracker.record_image("sales", count=len(spec_slides), size=size, quality="medium")
        except Exception:  # noqa: BLE001
            pass

    base: dict[str, Any] = {
        "output_type": label,
        "company_name": company_name,
        "slides_count": len(spec_slides),
        "redacted_price": redacted,
    }
    if not has_key:
        base.update(
            {
                "status": "spec_built",
                "spec_file": str(spec_path),
                "note": (
                    "已生成物料的完整文案与版式方案；出图能力还没开通，暂未生成成品图片。"
                    "开通后即可一键生成演示文稿与海报。"
                ),
            }
        )
        return base

    pptx = next(iter(sorted(out_dir.glob("*.pptx"))), None)
    contact = out_dir / "contact-sheet.png"
    from poc_pharma.feishu.ledger_links import ledger_link
    base.update(
        {
            "status": "generated",
            "pptx_path": str(pptx) if pptx else "",
            "contact_sheet_path": str(contact) if contact.exists() else "",
            "ledger_link": ledger_link("企业视觉物料台账"),
        }
    )

    # 方案B：真出图成功后自动记台账（失败不影响主体）。PPTX 作附件，价格合规抹除留痕。
    try:
        from poc_pharma.agents.sales.capabilities.enterprise_visual_to_bitable import (
            record_enterprise_visual_to_bitable,
        )

        await record_enterprise_visual_to_bitable(
            company_name=company_name,
            output_type=label,
            slides_count=len(spec_slides),
            redacted_price=redacted,
            asset_path=str(pptx) if pptx else None,
        )
    except Exception as e:  # noqa: BLE001 - 台账是附加功能，失败仅告警
        print(f"[企业视觉物料台账] 记录失败（不影响主体）: {e}")

    return base
