// 对话里同事生成的文件，翻回旧对话时按引用取回。后端：shared/upload_vault（origin=output·加密·默认 90 天·只会话本人）+
// GET /api/dashboard/output-files/{id}。当场那一轮仍走 base64 内联（各自的 MsgAtts 原路）；这里只管保存后「只剩引用」的
// 附件：图片 → 取回直接显示（点开交给调用方：2.0 放大预览 / 旧版下载）；文档 → 下载按钮，点了才取；取不到（过期 / 删了）
// → 一行灰字「文件已过期（保留 N 天）」（N 由后端随引用下发·旧后端没给就不写天数）；没权限（403·不是本人的 / 账号变了）
// → 一行灰字「这份文件取不到」（重试也没用，不给重试）；网络一时不通 → 可点的「暂时取不到，点一下重试」。新旧两个对话界
// 面共用，样式由调用方按各自外壳传（界面规矩照原样）。
import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { fetchOutputFileUrl } from "./api";
import { t, tf, useLang } from "./i18n";
import { refIdOf } from "./chatAtts";

type St = "idle" | "loading" | "ok" | "gone" | "deny" | "err";

/** 把 objectURL 存成本地文件（文件名用引用里的原名）。 */
export function saveObjectUrl(url: string, name: string): void {
  const a = document.createElement("a");
  a.href = url; a.download = name || "file";
  document.body.appendChild(a); a.click(); a.remove();
}

export function RefAtt({ att, chip, link, img, sub, onOpen }: {
  att: any;
  chip: CSSProperties;      // 文件名小标签 / 灰字那一行
  link: CSSProperties;      // 文档下载按钮
  img: CSSProperties;       // 图片
  sub: CSSProperties;       // 下载按钮里「下载」两个字
  onOpen?: (url: string, name: string) => void;   // 点图片
}) {
  useLang();
  const id = refIdOf(att);
  const name = String(att?.name || att?.ref?.name || "文件");
  const isImg = String(att?.mime || att?.ref?.mime || "").startsWith("image/");
  const [st, setSt] = useState<St>(isImg && id ? "loading" : "idle");
  const [url, setUrl] = useState("");
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const load = useCallback(async (): Promise<string> => {
    setSt("loading");
    try {
      const u = await fetchOutputFileUrl(id);
      if (alive.current) { setUrl(u); setSt("ok"); }
      return u;
    } catch (e: any) {
      if (alive.current) setSt(e?.status === 404 || e?.status === 410 ? "gone" : e?.status === 403 ? "deny" : "err");
      return "";
    }
  }, [id]);
  useEffect(() => { if (isImg && id) void load(); }, [isImg, id, load]);

  if (!id || st === "gone") {
    const days = Number(att?.ref?.days);
    return <span style={chip}>📎 {name} · {Number.isInteger(days) && days > 0 ? tf("文件已过期（保留 {n} 天）", { n: days }) : t("文件已过期")}</span>;
  }
  if (st === "deny") return <span style={chip}>📎 {name} · {t("这份文件取不到")}</span>;
  if (st === "err") {
    return <button type="button" onClick={() => void load()} style={{ ...chip, cursor: "pointer", fontFamily: "inherit" }}>
      📎 {name} · {t("暂时取不到，点一下重试")}</button>;
  }
  if (isImg) {
    if (st !== "ok" || !url) return <span style={chip}>📎 {name}</span>;
    return <span style={{ display: "inline-block" }}>
      <img src={url} alt={name} title={name} onClick={() => onOpen?.(url, name)}
        style={{ cursor: onOpen ? "zoom-in" : "default", ...img }} />
    </span>;
  }
  const download = async () => {
    const u = url || await load();
    if (u) saveObjectUrl(u, name);
  };
  return <button type="button" onClick={() => void download()} disabled={st === "loading"}
    style={{ ...link, cursor: st === "loading" ? "default" : "pointer", fontFamily: "inherit" }}>
    📎 {name} <span style={sub}>{st === "loading" ? t("请稍候…") : t("下载")}</span></button>;
}
