let auditFilter = "issues";
const feedTitles = {
  qq: "腾讯",
  sina: "新浪",
  yahoo: "Yahoo",
  lb: "长桥",
  alpaca: "Alpaca",
};
const reasons = {
  报价缺失: "未返回的股票仍保留在清单内。上次报价只供核对，不能触发交易提醒。",
  行情质量: "过期或冲突的报价不能用于触发。核对交易时段、来源和停牌情况。",
  日线不足: "缺少前一交易日数据或不足 100 根时跳过回测，不用假数据填补。",
  空仓偏差: "至少一组规则有过半股票没有交易。零收益可能来自空仓。",
  历史局限: "结果来自逐股历史模拟。数据源复权、上市时间与交易成本会影响结果。",
};
function healthStats() {
  const rows = S.coverage || [],
    a = S.inspection || {},
    study = a.result;
  const count = rows.filter((x) => x.received).length,
    issues = rows.filter((x) => x.issues.length),
    n = study ? study.total - study.skipped.length : 0;
  return { rows, a, study, count, issues, n };
}
function healthBrief() {
  const { rows, a, study, count, issues, n } = healthStats();
  return `<button class="brief7" id="health7" onclick="go(14)"><i class="${issues.length ? "warn7" : ""}">${symbol(14)}</i><span><b>${a.running ? a.phase + (a.total ? "　" + a.done + "/" + a.total : "") : "自动检查 " + (issues.length ? issues.length + " 项待核对" : "暂无异常")}</b><small>收到报价 ${count}/${rows.length}　${study ? "回测 " + n + "/" + study.total : "等待回测"}</small></span><em>详情 ›</em></button>`;
}
function progress7() {
  const { rows, a, study, count, issues, n } = healthStats();
  const pending = a.running || a.queued;
  return `<div class="status7"><div class="row"><h2>${a.queued ? "已排队" : esc(a.phase)}</h2><button id="inspect7" onclick="inspect7()" ${pending ? "disabled" : ""}>${pending ? "检查中" : "重新检查"}</button></div>
 <div class="meter7"><div><small>收到报价</small><strong>${count}<small> / ${rows.length}</small></strong></div><div><small>可用回测</small><strong>${study ? n : "—"}<small> / ${study?.total ?? S.count - 4}</small></strong></div><div><small>待核对</small><strong>${issues.length}</strong></div></div>
 ${a.running && a.total ? `<progress value="${a.done}" max="${a.total}"></progress>` : ""}
 <small>${a.checked ? "完成于 " + a.checked.slice(5, 19).replace("T", " ") + " 北京时间" : "打开应用后自动检查"} · 含 4 项指数，回测仅股票</small></div>`;
}
async function inspect7() {
  $("inspect7").disabled = true;
  try {
    const x = await api("inspect", "POST");
    toast(x.queued ? "已请求检查报价和补齐日线" : "自动任务正在运行");
    await sync();
    if (tab === 14) healthPage();
  } catch (e) {
    toast(e.message);
    if (tab === 14) $("inspect7").disabled = false;
  }
}
function healthPage() {
  const scroll = document.querySelector(".list7")?.scrollTop || 0;
  const { rows, a, study, issues } = healthStats();
  const data =
    auditFilter === "issues"
      ? issues
      : auditFilter === "all"
        ? rows
        : rows.filter((x) => x.market === auditFilter);
  const tips = (a.flags || [])
    .map((k) => `<li><b>${esc(k)}</b>　${esc(reasons[k])}</li>`)
    .join("");
  page.innerHTML = `<div class="inspection7">${progress7()}
 <div class="two7"><section class="card"><div class="row"><h2>逐项核对</h2><button class="link" onclick="go(9)">行情源 →</button></div>
 <div class="pills7">${Object.entries({
   issues: "异常 " + issues.length,
   all: "全部",
   ...markets,
 })
   .map(
     ([key, name]) =>
       `<button class="${auditFilter === key ? "primary" : ""}" onclick="auditFilter='${key}';healthPage()">${name}</button>`,
   )
   .join("")}</div>
 <div class="list7">${
   data
     .map((x) => {
       const v = x.issues.length
         ? x.issues.join(" · ")
         : x.closeOnly
           ? "休市同价复核"
           : x.opened
             ? "盘中报价"
             : "休市核对";
       return `<article class="item7"><div class="row"><b>${esc(x.name)} <small>${x.code}</small></b><strong>${x.cache ? "缓存 " : ""}${fmt(x.px, x.market === "HK" ? 3 : 2)}</strong></div>
 <p class="${x.issues.length ? "issue7" : "ok7"}">${esc(v)}</p>
 <small>报价　${esc(feedTitles[x.provider] || "—")}　${esc(x.stamp?.slice(0, 19).replace("T", " ") || "暂无")} · ${x.market === "US" ? "纽约" : "北京时间"}</small>
 <small>日线　${esc(x.source)} · ${x.count} 根历史样本${x.last ? " · 最新 " + esc(x.last) : ""}</small>
 </article>`;
     })
     .join("") || '<p class="ok7">这组没有待核对的数据。</p>'
 }</div>
 <p>缓存仅供核对。收到报价不代表行情实时。每个市场按当地日期剔除今天的日线。缺少最近一日可能是停牌或数据源延迟。</p></section>
 <div><section class="card"><div class="row"><h2>自动复盘</h2><button class="link" onclick="go(13)">均线研究 →</button></div>
 ${
   study
     ? `<p>${study.stamp.slice(5, 19).replace("T", " ")} 北京时间 · 单边成本 0.10% · 后段验证</p>
 ${table("规则 平仓笔数 未交易股数 收益中位数", study.profiles.map((p) => row(esc(p.name), p.trades, p.idle, pct(p.net))).join(""))}
 <p>${study.skipped.length ? "未纳入 " + study.skipped.map(esc).join("、") : "全部股票已参与"}。各股独立计算。</p>`
     : "<p>首轮检查后会自动显示结果。</p>"
 }
 <div class="row"><h3>检查摘要</h3>${tag(esc(a.model), "blue")}</div><ul>${tips || "<li>等待本轮检查结束。</li>"}</ul>
 ${phone ? `<button id="auto7" onclick="phone.autoMonitor(!phone.autoStart())">${phone.autoStart() ? "取消启动时后台监测" : "打开应用时自动开启后台监测"}</button><p>默认只在打开时自动检查。开启后，即使切到其他应用也能继续，系统节电设置和时限仍生效。点顶部“停止后台”可一并关闭自动开启。</p>` : ""}<button id="ask7" onclick="prompt7()">生成复核提示词</button> <button id="diagnostic7" onclick="diagnostics7()">导出排查报告</button>
 <p>仅包含股票代码、报价时间、来源、数据缺口和回测统计。文件会显示自选代码，分享前请核对。无账户、持仓和密钥。</p></section>
 ${historyHealth()}<section class="card"><h2>未看到交易记录？</h2><p>各设备独立存储。模拟成交和信号记录各有清单，休市或未触发不会产生真实成交。手机不读取电脑账本。</p><div class="pills7"><button onclick="go(4)">信号记录</button><button onclick="go(5)">模拟账户</button></div></section></div></div></div>`;
  document.querySelector(".list7").scrollTop = scroll;
}
function diagnostics7() {
  const { rows, study } = healthStats();
  const json = JSON.stringify(
    {
      version: "8.4.1",
      stamp: S.stamp,
      market: S.opened,
      quotes: rows.map(
        ({ code, stamp, provider, cache, source, count, last, issues }) => ({
          code,
          stamp,
          provider,
          cache,
          source,
          count,
          last,
          issues,
        }),
      ),
      study,
    },
    null,
    2,
  );
  if (phone) return phone.save(json);
  const el = document.createElement("a");
  el.href = URL.createObjectURL(new Blob([json], { type: "application/json" }));
  el.download = "Guanchao-check.json";
  el.click();
  setTimeout(() => URL.revokeObjectURL(el.href), 5000);
}

function prompt7() {
  const { rows, study, count, issues } = healthStats();
  const facts = {
    检查时间: S.stamp,
    股票和指数总项: rows.length,
    收到报价: count,
    待核对: issues.length,
    仅缓存: rows.filter((x) => x.cache).length,
    跨源冲突: rows.filter((x) => x.issues.includes("跨源价格冲突")).length,
    当前开市: S.opened,
    评估时间: study?.stamp,
    股票总数: study?.total,
    样本跳过: study?.skipped.length,
    后段分组: study?.profiles,
  };
  const prompt =
    "请作为量化数据质量复核员分析下面的本机统计。仅使用给定数字，不要推测个人持仓、账户或实时市场。\n" +
    "先核算报价覆盖率和回测覆盖率，分别说明分母是否含指数。把休市、延迟、缺数和零交易分开，数据不够时注明无法判断。\n" +
    "逐组解释 trades 平仓笔数、idle 未交易股数、net 收益率中位数、draw 最大回撤中位数，后两项单位为百分比。单边成本为 0.10%，逐股独立模拟，包含空仓。禁止把中位数解释为组合收益、把无交易解释成风险低。\n" +
    "最后列出按紧迫度排序的三条数据核实建议，每条引用一项原始数字，写明还缺什么证据。不提供买卖指令或承诺收益。\n" +
    JSON.stringify(facts, null, 2);
  detail(
    "自有模型复核",
    `<p>以下内容仅含汇总数据，不含股票代码、账户或交易记录。可选中复制到自己的模型，应用不会自动外发。</p><textarea id="prompt7" readonly style="width:100%;height:46vh;line-height:1.65;padding:12px;font-size:14px">${esc(prompt)}</textarea><button onclick="$('prompt7').focus();$('prompt7').select()">全选提示词</button>`,
  );
}
