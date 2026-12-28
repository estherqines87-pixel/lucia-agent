"""单图 AI 出图（gpt-image-2）——供产品图等复用。

生图供应方可切换（B）：地址 / 钥匙 / 型号都从 `shared/model_registry.image_endpoint()` 现读——默认**直连官方地址**（生
图自己的地址变量 `IMAGE_BASE_URL` 可覆盖·钥匙 `IMAGE_API_KEY`，没写时沿用原来共用的那一把）。没配钥匙 → 返回 ok=False
（调用方回退本地 Pillow·不计费·不出本服务器）。出图失败也返回 ok=False、绝不抛——绝不拖垮 Agent。

价格红线：本模块只负责"把给定 prompt 出成图"，**prompt 由调用方构建、绝不含价格**
（rx_filter 抓不到图内烤进去的文字，所以价格在源头就不进 prompt）。
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

from poc_pharma.shared import model_registry


def gpt_image_available() -> bool:
    """是否能真出图（配了当前生图供应方的钥匙）。否 → 调用方回退本地 Pillow（免费·不计费）。"""
    return model_registry.image_available()


def _usage_tokens(result: object) -> tuple[int, int]:
    """从图像 API 响应读真实 token usage(输入文字, 输出图像)。无 usage 字段→(0,0)，调用方按尺寸/质量估。"""
    u = getattr(result, "usage", None)
    if not u:
        return 0, 0
    in_t = int(getattr(u, "input_tokens", 0) or 0)
    out_t = int(getattr(u, "output_tokens", 0) or 0)
    return in_t, out_t


def generate_image(prompt: str, out_path: Path, size: str = "1024x1024",
                   quality: str = "medium") -> dict[str, object]:
    """出一张图存到 out_path（供应方 / 地址 / 型号见 model_registry.image_endpoint）。返回 {ok, in_tokens, out_tokens}（绝不抛）。

    in/out_tokens = API 返回的真实 token(按 token 计费用)；无 key/失败 → ok=False(调用方回退本地)。
    阻塞调用（OpenAI 同步 SDK，每张约 30~60s）；调用方用 asyncio.to_thread + 后台任务跑。
    """
    miss = {"ok": False, "in_tokens": 0, "out_tokens": 0}
    if not gpt_image_available():
        return miss
    ep = model_registry.image_endpoint()
    if ep["api"] != "openai_images":      # 登记了但这里还没接的接口形状：不出图（回退本地），绝不拿别的地址硬试
        return miss
    try:
        from openai import OpenAI
        client = OpenAI(base_url=ep["base_url"], api_key=os.environ.get(ep["key_env"]))
        result = client.images.generate(model=ep["model"], prompt=prompt, size=size, quality=quality)
        data = getattr(result, "data", None)
        if not data:
            return miss
        item = data[0]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        b64 = getattr(item, "b64_json", None)
        if b64:
            out_path.write_bytes(base64.b64decode(b64))
        else:
            url = getattr(item, "url", None)
            if not url:
                return miss
            import requests
            resp = requests.get(url, timeout=300)
            resp.raise_for_status()
            out_path.write_bytes(resp.content)
        in_t, out_t = _usage_tokens(result)
        return {"ok": True, "in_tokens": in_t, "out_tokens": out_t}
    except Exception as exc:  # noqa: BLE001 - 出图失败→回退本地，绝不抛
        print(f"[ai_image] 出图失败(回退本地): {type(exc).__name__}: {exc}")
        return miss
