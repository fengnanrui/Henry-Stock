const profiles6 = { classic: "经典", confirm: "趋势确认", quiet: "低波动" };
let pick6 = "",
  fee6 = 10,
  request6 = 0;
function open6(i, k = "") {
  if (dlg.open) dlg.close();
  pick6 = k;
  go(i);
}
function choices6(us = false) {
  const keys = us
    ? Object.keys(S.rows).filter((k) => k.startsWith("us"))
    : S.coverage.slice(4).map((x) => x.code);
  if (!keys.includes(pick6))
    pick6 = keys.includes("usAAPL") ? "usAAPL" : keys[0] || "";
  return keys
    .map(
      (k) =>
        `<option value="${k}" ${k === pick6 ? "selected" : ""}>${esc(S.rows[k]?.name || S.coverage.find((r) => r.code === k)?.name || k)} · ${k}</option>`,
    )
    .join("");
}
function empty6() {
  page.innerHTML =
    '<section class="card"><h2>等待股票数据</h2><p>检查行情后重新打开此页。</p><button onclick="go(9)">行情设置</button></section>';
}
function study6() {
  const choices = choices6();
  if (!choices) return empty6();
  page.innerHTML = `<section class="card six6"><div class="row"><h2>趋势实验室</h2>${tag("当前 · " + profiles6[S.trend], "blue")}</div>
  <div class="form6"><label>评估股票<select id="study6" onchange="pick6=this.value;load6()">${choices}</select></label>
  <label>单边综合成本<select id="cost6" onchange="fee6=Number(this.value);$('basket6').innerHTML='';basketID++;load6()">${[0, 5, 10, 20, 50, 100].map((n) => `<option value="${n}" ${fee6 === n ? "selected" : ""}>${(n / 100).toFixed(2)}%</option>`).join("")}</select></label></div>
  <div class="row"><select id="area6" onchange="$('basket6').innerHTML='';basketID++"><option value="ALL">全部市场</option><option value="CN">A 股</option><option value="HK">港股</option><option value="US">美股</option></select><button id="batch6" onclick="basket6()">评估整个股票池</button></div><div id="basket6"></div>
  <div id="eval6"></div></section>`;
  load6();
}
function curve6(values) {
  const lo = Math.min(0, ...values),
    hi = Math.max(0, ...values);
  const y = (n) => 90 - (80 * (n - lo)) / (hi - lo || 1);
  return `<svg class="curve6" viewBox="0 0 300 102" preserveAspectRatio="none" aria-label="验证段逐日收益曲线"><path d="M0 ${y(0)}H300" stroke="#91a9c4" stroke-dasharray="4 4"/><polyline points="${[0, ...values].map((v, i) => [(300 * i) / values.length, y(v)].join(",")).join(" ")}" fill="none" vector-effect="non-scaling-stroke" stroke="#2868ea" stroke-width="2"/></svg>`;
}
async function load6() {
  const id = ++request6;
  const dest = $("eval6");
  dest.innerHTML = '<p class="note">正在按日期逐日计算…</p>';
  try {
    const data = await api("study/" + pick6 + "?bps=" + fee6);
    if (id !== request6 || tab !== 13) return;
    if (!data.results) {
      dest.innerHTML = `<p>已加载 ${data.count} 根日线，至少需要 ${data.needed} 根。等待日线更新或选择其他股票。</p><button onclick="load6()">重新检查</button>`;
      return;
    }
    dest.innerHTML = `<div class="band6"><small>${esc(data.source)} · ${data.count} 根日线 · 前 60 根预热</small>
    <h3>后段验证　${data.split} — ${data.until}</h3>
    <span>同期买入持有　${fmt(data.results[0].late.benchmark)}%</span></div>
    <div class="studies6">${data.results
      .map((p) => {
        const l = p.late;
        return `<article class="profile6"><div class="row"><h3>${p.title}</h3>${p.key === S.trend ? tag("已应用", "blue") : ""}</div><small>后段累计收益</small><strong>${pct(l.net)}</strong>
      ${curve6(l.curve)}
      <div class="metrics6"><span>最大回撤<b>${fmt(l.draw)}%</b></span><span>已平仓<b>${l.trades} 笔</b></span><span>胜率<b>${l.win == null ? "—" : l.win + "%"}</b></span></div>
      <p>前段收益　${pct(p.early.net)}　·　${p.early.trades} 笔</p>
      <p class="note">${esc(p.rule)}</p>
      <details><summary>查看后段交易${l.holding ? " · 期末仍持仓" : ""}</summary>${l.deals.map((d) => `<p>${d.buy.slice(5)} → ${d.sell.slice(5)}　${pct(d.net)}</p>`).join("") || "<p>没有已平仓交易</p>"}</details>
      ${l.trades < 10 ? '<small class="risk6">少于 10 笔，样本有限</small>' : ""}
      <button class="apply6" ${p.key === S.trend ? "disabled" : ""} onclick="choose6('${p.key}')">${p.key === S.trend ? "当前观察规则" : "用于趋势观察"}</button></article>`;
      })
      .join("")}</div>
    <details class="desc6" open><summary>如何理解结果</summary>
    <p>前段从 ${data.since} 开始，后段独立空仓起算。剔除交易所当地今天的日线。按收盘信号，在下一根有成交量的日线开盘模拟买入。收盘跌破 MA20 或持有满 10 根时，下一开盘尝试退出。停牌当日跳过。期末持仓按收盘估值。</p>
    <p>本页仅测趋势入场规则。假设全仓、允许零股，按选定成本双向扣费。未模拟价格限制、市场冲击、汇率和真实交易权限。单股历史结果受样本选择和复权影响，不能代表实盘表现。反复选参后，后段也不能视为独立样本。</p></details>`;
  } catch (e) {
    dest.textContent = e.message;
  }
}
function choose6(key) {
  detail(
    "应用" + profiles6[key] + "规则",
    `<p>将本机全部股票的趋势观察切换为「${profiles6[key]}」。仅保存均线研究偏好，不更改手册计划。</p><button class="primary" id="confirm6" onclick="apply6('${key}')">确认应用</button>`,
  );
}
async function apply6(key) {
  await api("trend/" + key, "POST");
  dlg.close();
  await sync();
  study6();
  toast("已更新趋势观察规则");
}
let basketID = 0;
async function basket6() {
  const target = $("basket6"),
    id = ++basketID,
    area = $("area6").value,
    fee = fee6;
  const keys = S.coverage
    .slice(4)
    .filter((x) => area === "ALL" || x.market === area)
    .map((x) => x.code);
  const data = [],
    skipped = [];
  for (let k of keys) {
    if (id !== basketID || !target.isConnected) return;
    target.textContent =
      "正在评估 " +
      (data.length + skipped.length + 1) +
      " / " +
      keys.length +
      "　" +
      k;
    try {
      const v = await api("study/" + k + "?bps=" + fee);
      if (v.results) data.push(v);
      else skipped.push(k);
    } catch {
      skipped.push(k);
    }
  }
  if (id !== basketID || !target.isConnected) return;
  if (!data.length) {
    target.textContent = "没有可用的日线样本，请稍后重试。";
    return;
  }
  const median = (a) => {
    a.sort((x, y) => x - y);
    return (
      (a[Math.floor(a.length / 2)] + a[Math.floor((a.length - 1) / 2)]) / 2
    );
  };
  target.innerHTML = `<section class="desc6" id="batchResult6"><h3>后段对比 · ${data.length} / ${keys.length} 只有效</h3>
 ${table(
   "规则 平仓笔数 未交易股数 收益中位数 回撤中位数",
   Object.entries(profiles6)
     .map(([key, n]) => {
       const a = data.map((v) => v.results.find((r) => r.key === key).late);
       return row(
         n,
         a.reduce((s, r) => s + r.trades, 0),
         a.filter((r) => !r.trades && !r.holding).length,
         pct(median(a.map((r) => r.net))),
         fmt(median(a.map((r) => r.draw))) + "%",
       );
     })
     .join(""),
 )}
 <p class="note" id="sources6">${[...new Set(data.map((x) => x.source))].map((n) => esc(n) + " " + data.filter((x) => x.source === n).length + " 只").join(" · ")}。不同来源的复权口径会影响结果。</p>
 <p class="note">逐股独立计算，包含空仓。各股验证日期可能不同，结果不代表组合收益。未交易表示既无平仓也无期末持仓。${skipped.length ? "样本不足或数据异常，已跳过 " + esc(skipped.join("、")) : ""}</p></section>`;
}
