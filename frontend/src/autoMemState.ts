// 设置页「自动记忆」（含「公司规矩」一类）的读取与删改状态。原来：读取失败与「真的没有」同样显示「暂无条目」；删除 / 修
// 改 / 「仍有效」先改界面再发请求，请求失败（网络 / 500 /后端回 ok=false）时界面照样显示已删已改、没有任何提示——老板以
// 为规矩已经撤了，AI 同事其实还按旧规矩办。现在：读取分三态（读到 / 旧后端 404 / 其它失败＝如实说 + 重试）；删改先改界
// 面，失败立刻改回去并提示一句。
import { useCallback, useEffect, useRef, useState } from "react";
import { api, hasBackend, isLoggedIn } from "./api";
import { t, td } from "./i18n";
import { loadErrMsg } from "./panelState";

export type AutoMemLoad = "loading" | "ok" | "old" | "err";
type Item = Record<string, any> & { id: number };

/** 失败提示：后端给了人话用它（过词典），否则用通用句。 */
function failText(e: any, dflt: string): string {
  const d = loadErrMsg(e);
  return d ? td(d) : t(dflt);
}

export function useAutoMem(demo: boolean | undefined, ping: (m?: string) => void) {
  const real = !demo && hasBackend() && isLoggedIn();
  const [items, setItems] = useState<Item[]>([]);
  const [st, setSt] = useState<AutoMemLoad>(real ? "loading" : "ok");
  const [err, setErr] = useState("");
  const cur = useRef<Item[]>([]);
  const put = (v: Item[]) => { cur.current = v; setItems(v); };
  const load = useCallback(async () => {
    if (!real) return;
    setSt("loading"); setErr("");
    try {
      const r: any = await api.autoMemList();
      if (!r || !Array.isArray(r.items)) { setSt("err"); return; }   // 回包不成形＝读不到，别显示成「暂无条目」
      put(r.items); setSt("ok");
    } catch (e: any) {
      if (e?.status === 401) return;   // 会话过期由全局处理送回登录
      setErr(loadErrMsg(e)); setSt(e?.status === 404 ? "old" : "err");
    }
  }, [real]);
  useEffect(() => { void load(); }, [load]);

  /** 先改界面、再发请求；请求失败或后端回 ok=false → 改回去并提示（后端带了原因就用原因）。 */
  const run = async (next: Item[], call: () => Promise<any>, failMsg: string) => {
    const before = cur.current;
    put(next);
    try {
      const r: any = await call();
      if (r && r.ok === false) { put(before); ping(r.reason ? td(String(r.reason)) : t(failMsg)); return false; }
      return true;
    } catch (e: any) {
      put(before); ping(failText(e, failMsg));
      return false;
    }
  };
  const edit = (id: number, content: string) =>
    run(cur.current.map((x) => (x.id === id ? { ...x, content } : x)), () => api.autoMemUpdate(id, content), "没改成，请稍后再试");
  const remove = (id: number) =>
    run(cur.current.filter((x) => x.id !== id), () => api.autoMemDelete(id), "没删成，这条还在，请稍后再试");
  const touch = (id: number) =>
    run(cur.current.map((x) => (x.id === id ? { ...x, stale: false } : x)), () => api.autoMemTouch(id), "没标成，请稍后再试");
  return { items, st, err, reload: load, edit, remove, touch };
}
