"""能力 8: 产品营销图生成（切 gpt-image-2 付费出图）。

出图：**优先 gpt-image-2**（与企业视觉物料同后端）·按张扣积分；无 `OPENAI_API_KEY` 或出图失败
→ 回退本地 Pillow 渲染（免费·**不计费**）。
长任务（gpt-image-2 每张 30~60s）：有 key + 有飞书会话 → **后台出图、秒回"正在生成"、完成推回会话**
（同企业视觉物料），不卡爆回复 deadline；无会话（直连/测试）→ 同步出图。

价格红线：图 prompt **绝不含价格**（rx_filter 抓不到图里烤进去的文字）——prompt 只用品名/规格/
适应症/卖点；价格只在文字回复里给（本能力查的 price 仅供本地 Pillow 回退卡片用，OTC 才有值、
Rx 经 lookup_price 价格红线层恒为 None）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from poc_pharma.agents.sales.capabilities.price_lookup import lookup_price
from poc_pharma.db.db_client import fetch_product_by_id
from poc_pharma.generators.ai_image import generate_image as _gpt_image
from poc_pharma.generators.ai_image import gpt_image_available
from poc_pharma.generators.image_designer import generate_product_card
from poc_pharma.jinnang.product_knowledge import _DOC_PLACEHOLDER, knowledge_for_doc
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

# 后台出图任务句柄（持引用防 GC；完成即丢弃）
_BG_TASKS: set[Any] = set()

# ── 中 / 英 / 马：产品图上的文字、出图说明、推回会话的两句按本轮原话语种 ──
# 给同事的工具结果里不出型号名——客户可见面不许出模型名 / 厂商名，同事会照抄。改前中文出图说明「正在用 gpt-image-2 生成…」、
# 同步结果字段 engine="gpt-image-2"；现在说明不带型号、engine 只给 ai / local。型号名只留在服务端日志（print）里。
_LANG_NAME = {"en": "English", "ms": "Malay (Bahasa Melayu)"}
_PROMPT_LANG = {"zh": "Chinese", **_LANG_NAME}   # 出图提示里「图上用什么语言」
_P_TEXT: dict[str, dict[str, str]] = {
    "missing": {"zh": "产品 {pid} 不存在", "en": "Product {pid} does not exist", "ms": "Produk {pid} tidak wujud"},
    "async": {"zh": "正在生成「{n}」的产品图（约 30~60 秒），完成后自动发到本会话，请稍候、不用重复发。",
              "en": "Generating the product image for “{n}” (about 30–60 seconds). It will be sent to this chat "
                    "automatically when ready — no need to ask again.",
              "ms": "Sedang menjana imej produk untuk “{n}” (kira-kira 30–60 saat). Ia akan dihantar ke sembang ini "
                    "secara automatik apabila siap — tidak perlu minta lagi."},
    "failed": {"en": "⚠️ The product image for {n} could not be generated. Please try again later. — Aria",
               "ms": "⚠️ Imej produk untuk {n} tidak dapat dijana. Sila cuba lagi nanti. — Aria"},
    "done": {"en": "✅ The product image for {n} is ready. 📎 See the attachment.\n",
             "ms": "✅ Imej produk untuk {n} sudah siap. 📎 Lihat lampiran.\n"},
}


def _build_prompt(p: dict[str, Any]) -> str:
    """产品营销图 prompt（价格红线：绝不含价格·只用品名 / 规格 / 适用说明 / 卖点）。

    图上文字按语种（p["lang"]·没有 = 中文）；**行业中性**（中文同改：改前中文提示写死「premium pharmaceutical product
    marketing poster」「clean professional health/pharma aesthetic」——产品已与药企无关）；「待企业核实」占位不进提示（
    改前中文规格查不到时把「—（待企业核实）」原样写进提示）。"""
    lang = p.get("lang") if p.get("lang") in _LANG_NAME else "zh"
    q = ("「", "」") if lang == "zh" else ("“", "”")
    pts = "".join(f"{q[0]}{x}{q[1]}" for x in (p.get("indication"), p.get("advantage")) if x and x != _DOC_PLACEHOLDER)
    spec = p.get("spec") if p.get("spec") != _DOC_PLACEHOLDER else ""
    lname = _PROMPT_LANG[lang]
    return (
        f"premium product marketing poster, full-image with native {lname} text.\n"
        f"Product: {p.get('product_name') or ('产品' if lang == 'zh' else '')}. Spec: {spec or ''}.\n"
        f"Key points: {pts}.\n"
        f"Company: {p.get('company_name') or ''}.\n"
        "Visual: clean professional aesthetic, product hero, blue-white-gold brand system.\n"
        "Style: trustworthy, modern, print quality.\n"
        f"Requirements: readable {lname} headings, short labels, no watermark, no random letters, "
        "no fake QR, no fake certificates, NO price numbers, no clutter."
    )


def _bill_image(res: dict[str, Any]) -> None:
    """真用 gpt-image-2 出图后按 token 扣积分（读 API 真实 usage·无则按尺寸/质量估）。best-effort。"""
    try:
        from poc_pharma.shared import usage_tracker
        usage_tracker.record_image(
            "sales", in_tokens=int(res.get("in_tokens", 0) or 0),
            out_tokens=int(res.get("out_tokens", 0) or 0), size="1024x1024", quality="medium")
    except Exception:  # noqa: BLE001
        pass


async def _record_bitable(product: dict[str, Any], product_id: str, kb: dict[str, Any],
                          output_path: Path) -> None:
    """产品图记台账（失败不影响主体）。"""
    try:
        from poc_pharma.agents.sales.capabilities.product_image_to_bitable import (
            record_product_image_to_bitable,
        )
        await record_product_image_to_bitable(
            product_name=product["product_name"],
            product_id=product_id,
            specification=product.get("spec") or "",
            indication=kb["indication"],  # 只持久化核实知识(查无=占位)，台账不落编造
            image_path=str(output_path),
        )
    except Exception as e:  # noqa: BLE001
        print(f"[产品图台账] 记录失败（不影响主体）: {e}")


async def _gen_deliver_async(
    prompt: str, product_data: dict[str, Any], output_path: Path, *,
    feishu_chat_id: str, product: dict[str, Any], product_id: str, kb: dict[str, Any],
) -> None:
    """后台：gpt-image-2 真出图(30~60s) → 推回会话 → 扣分 + 记台账。脱离回复 deadline。"""
    from poc_pharma.agents.sales.capabilities.enterprise_visual_gen import (
        _sales_feishu,
        _send_text_safe,
    )
    res: dict[str, Any] = {"ok": False, "in_tokens": 0, "out_tokens": 0}
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(_gpt_image, prompt, output_path, "1024x1024", "medium"), timeout=300)
    except Exception as e:  # noqa: BLE001
        print(f"[产品图] gpt-image-2 出图异常: {e}")
    lang = product_data.get("lang") if product_data.get("lang") in _LANG_NAME else "zh"   # E8-4（中文那两句原样）
    if not res.get("ok"):   # 出图失败/超时 → 回退本地 Pillow（免费），用户仍拿到图
        try:
            await asyncio.to_thread(generate_product_card, product_data, output_path)
        except Exception as e:  # noqa: BLE001
            await _send_text_safe(
                feishu_chat_id, f"⚠️ {product['product_name']} 产品图生成失败了，请稍后再试~ —— Aria" if lang == "zh"
                else _P_TEXT["failed"][lang].format(n=product["product_name"]))
            print(f"[产品图] 本地回退也失败: {e}")
            return
    try:
        await _sales_feishu().send_file(feishu_chat_id, str(output_path), output_path.name)
    except Exception as e:  # noqa: BLE001
        print(f"[产品图] 文件推送失败: {e}")
    from poc_pharma.feishu import workspace as _ws
    from poc_pharma.feishu.ledger_links import ledger_link
    # 中央多租户·托管企业：台账不写 → 不说「已记入」（单租户这一行与原来一字不差）
    if lang == "zh":
        _ledger_line = f"📊 已记入飞书{ledger_link('产品图台账')}\n" if _ws.links_allowed() else ""
        await _send_text_safe(
            feishu_chat_id,
            f"✅ {product['product_name']} 产品图已生成。📎成品见附件。\n"
            f"{_ledger_line}—— 销售助理 Aria")
    else:
        _ledger_line = f"📊 Feishu: {ledger_link('产品图台账')}\n" if _ws.links_allowed() else ""
        await _send_text_safe(feishu_chat_id,
                              _P_TEXT["done"][lang].format(n=product["product_name"]) + f"{_ledger_line}— Aria")
    if res.get("ok"):
        _bill_image(res)                    # 真出图才扣分（按真实 token）；本地回退免费不计费
    await _record_bitable(product, product_id, kb, output_path)
    # 出图完成 → 主动冒给 WorkBuddy 秘书（team→老板）。best-effort·绝不阻断。中央多租户：带上发起这次出图的那家企业（会话号
    # /发起人·后台任务继承了请求上下文），原来不带 → 通知链认不出归属整条丢掉。单租户不带（调用与原来一致）。
    try:
        from poc_pharma.shared import tenant
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(f"Aria 已出好产品图：{product['product_name']}", "Aria",
                               **await tenant.request_eid_kw())
    except Exception:  # noqa: BLE001
        pass


async def generate_product_image(
    product_id: str,
    customer_id: str | None = None,
    company_name: str = "",
    output_dir: Path | None = None,
    feishu_chat_id: str | None = None,
) -> dict[str, Any]:
    """生成产品营销图（gpt-image-2·失败回退本地 Pillow）。"""
    company_name = (company_name or "").strip() or await company_display_name()
    from poc_pharma.shared import doc_lang
    lang = await doc_lang.resolve()   # E8-4：本轮原话语种（判不出 = zh = 与改前一样）
    product = await fetch_product_by_id(product_id)
    if not product:
        return {"error": doc_lang.pick(_P_TEXT["missing"], lang).format(pid=product_id)}

    price = None
    if customer_id:
        price_info = await lookup_price(product_id, customer_id)
        price = price_info.get("applicable_price")   # 价格红线层：Rx 恒 None；仅供本地卡片回退

    # 防编造：适应症/卖点 只从核实知识库取(external 门控处方药)；查无→占位。规格读真实 spec。
    kb = knowledge_for_doc(product.get("generic_name") or product["product_name"], external=True)
    product_data = {
        "product_name": product["product_name"],
        "spec": product.get("spec") or _DOC_PLACEHOLDER,
        "indication": kb["indication"],
        "advantage": kb["selling"],
        "price": price,
        "company_name": company_name,
    }
    if lang != "zh":   # E8-4：英 / 马卡片与出图提示（中文不加这个键＝生成器与 prompt 走原来那段）
        product_data["lang"] = lang

    output_dir = output_dir or _writable_output_dir()   # 不可写自动回落 /tmp
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = product["product_name"].replace("/", "_").replace(" ", "")
    # 文件名不带内部产品编号（E8 修·内部编号不念给用户·中文同改：原来 产品图_<品名>_<产品编号>_<时间>.png）
    output_path = output_dir / f"{doc_lang.file_prefix('product_image', lang)}_{safe_name}_{timestamp}.png"
    prompt = _build_prompt(product_data)   # 价格红线：无价格

    from poc_pharma.feishu.ledger_links import ledger_link

    # Dashboard(dash:)/秘书接入(workbuddy) 会话不是飞书 chat：异步分支推不回去且不返回 image_path
    # → 前端永远收不到图。这类会话走下面的同步出图（agent.py 已挡一道，这里纵深再挡一道）。
    if feishu_chat_id and str(feishu_chat_id).startswith(("dash:", "workbuddy")):
        feishu_chat_id = None
    # 有 key + 有飞书会话 → 后台异步出图（gpt-image-2 慢），秒回；完成后推回会话 + 扣分 + 记台账。
    if gpt_image_available() and feishu_chat_id:
        task = asyncio.create_task(_gen_deliver_async(
            prompt, product_data, output_path, feishu_chat_id=feishu_chat_id,
            product=product, product_id=product_id, kb=kb))
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
        return {
            "status": "generating_async",
            "product_name": product["product_name"],
            "note": doc_lang.pick(_P_TEXT["async"], lang).format(n=product["product_name"]),
        }

    # 无会话（直连/测试）：有 key 同步真出图；无 key 回退本地 Pillow（免费·不计费）
    res: dict[str, Any] = {"ok": False, "in_tokens": 0, "out_tokens": 0}
    if gpt_image_available():
        res = await asyncio.to_thread(_gpt_image, prompt, output_path, "1024x1024", "medium")
    if not res.get("ok"):
        await asyncio.to_thread(generate_product_card, product_data, output_path)

    if res.get("ok"):
        _bill_image(res)                    # 真出图才扣分（按真实 token）
    await _record_bitable(product, product_id, kb, output_path)
    return {
        "image_path": str(output_path),
        "product_name": product["product_name"],
        "engine": "ai" if res.get("ok") else "local",   # 不把型号名交给同事（E8 修）
        "ledger_link": ledger_link("产品图台账"),
    }
