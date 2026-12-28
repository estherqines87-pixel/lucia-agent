// 隔离与演练 ›「演示企业」（只老板·只读）。演示 / 练习企业＝独立企业号的假数据公司，和真实数据完全隔开；只在多企业隔离
// 生效的托管部署上由服务方开通。客户机（单企业部署）如实说「这里不能建」+ 为什么 + 练习用什么代替。托管部署：列出挂在本
// 企业名下的练习企业（邀请码给新员工注册）。
import { useCallback, useEffect, useState } from "react";
import { copyText } from "./copyText";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsBtn, QsCard, QsDot, QsRow, QsSkelRow } from "./SysUI";

type Item = { enterprise_id: number; name: string; purpose_label: string; invite_code: string; expires_at: number | null; status: string };

export default function DemoEnterprisePanel({ demo, notify }: { demo?: boolean; notify: (m: string) => void }) {
  useLang();
  const [d, setD] = useState<any>(null);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setD({ available: false, note: "这台服务器是单企业部署，演示企业没法和真实数据完全隔开，所以不能在这里建。练习可以用「试验场」和「流程试跑」，它们不写真实数据。", items: [] }); setLs("ok"); return; }
    try { setD(await iso.demoMine()); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  const items: Item[] = d?.items || [];
  const copy = async (s: string) => { if (await copyText(s)) notify(t("已复制")); };
  return (
    <QsCard title={t("演示和练习企业")} sub={t("假数据公司，独立企业号，和真实数据完全隔开")}>
      {ls === "loading" ? <QsSkelRow i={0} />
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能查看演示企业")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : !d?.available ? <div className="qs-note">{td(String(d?.note || ""))}</div>
        : (<>
          <div className="qs-note">{t("销售演示用的公司由服务方开通；新员工练手的「练习企业」开通后会出现在这里，把邀请码发给新员工注册即可。练习企业里的 AI 用量从它自己的积分里扣。")}</div>
          {!items.length ? <div className="qs-note">{t("还没有挂在本公司名下的练习企业。需要的话请联系服务方开通。")}</div>
            : items.map((it, i) => (
              <QsRow key={it.enterprise_id} i={i} first={i === 0} lead={<QsDot state={it.status === "active" ? "ok" : "off"} />}
                title={td(it.name)}
                desc={`${t(it.purpose_label)} · ${t("邀请码")} ${it.invite_code}${it.expires_at ? ` · ${t("到期")} ${new Date(it.expires_at * 1000).toISOString().slice(0, 10)}` : ""}`}
                right={<QsBtn sm onClick={() => copy(it.invite_code)}>{t("复制邀请码")}</QsBtn>} />
            ))}
        </>)}
    </QsCard>
  );
}
