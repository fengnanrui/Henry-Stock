let auditRecord;
async function researchPage(id) {
  let ver = ++seq;
  const data = await api("report" + (id ? "?i=" + id : ""));
  if (ver !== seq || tab !== 6) return;
  const r = data.current;
  page.innerHTML =
    `<div class="toolbar"><h2>每日计划</h2>
 <select onchange="researchPage(+this.value)">${data.versions.map(([i, d, t]) => `<option value="${i}" ${r?.id === i ? "selected" : ""}>${d} · v${i} · ${t.slice(11, 16)}</option>`).join("")}</select>
 <button onclick="mapping()">联动设置</button><button onclick="makePlan(this)">重新生成</button>
 ${r ? `<button onclick="exportPlan(${r.id})">导出数据</button><button class="primary" onclick="printCard()">打印执行卡</button>` : ""}</div>` +
    (r
      ? (r.day < S.today
          ? '<div class="banner warn">当前展示历史档案，今天没有可用研究稿。请核对行情与生效计划。</div>'
          : "") + renderResearch(r)
      : `<div class="card">${esc(data.status.research || "正在整理前一日收盘和全球市场…")}</div>`);
}
async function makePlan(el) {
  el.disabled = true;
  el.textContent = "正在采集…";
  try {
    if (await api("generate", "POST")) await researchPage();
  } finally {
    el.disabled = false;
    el.textContent = "重新生成";
  }
}
function mapping() {
  const m = {};
  for (let x of reportData?.links || []) (m[x.src] ??= []).push(x.dst);
  modal(
    "外盘 → A 股映射",
    '<p class="note">编辑目标代码，保存后下一版出稿使用。</p><textarea id="maps">' +
      esc(JSON.stringify(m, null, 2)) +
      "</textarea>",
    async () => {
      await api("mapping", "POST", JSON.parse($("maps").value));
      toast("映射已保存");
    },
  );
}
async function evidence(i) {
  const x = await api("evidence/" + i);
  detail(
    "提醒依据",
    `<p><i class="badge ${x.level}"></i><b>${esc(x.msg)}</b></p><p class="note">${x.stamp} · 规则 ${esc(x.rule)} · ${x.confidence}</p><p>${x.risk}</p><div>${checks(x.checks)}</div><details><summary>原始行情、当时计划和未通过条件</summary><pre>${esc(JSON.stringify(x, null, 2))}</pre></details>`,
  );
}
async function reviewPage() {
  const rec = await api("audit");
  if (tab !== 7) return;
  auditRecord = rec;
  const st = rec.stats;
  page.innerHTML = `<div class="toolbar"><h2>收盘对账与纪律</h2><button onclick="go(2)">计划版本</button><button class="primary" onclick="lesson()">记录纪律</button></div>
 <div class="cash box">${[
   ["最大回撤", pct(st.drawdown)],
   ["卖出盈利比例", pct(st.win)],
   ["平均盈亏比", value(st.ratio)],
 ]
   .map(
     ([k, v]) =>
       `<div class="card"><small>${k}</small><div class="value">${v}</div></div>`,
   )
   .join("")}</div>
 <section class="card box"><div class="row"><h2>模拟净资产 · CNY</h2><small>收盘市值与可用现金之和</small></div>${st.curve.length ? '<div id="navplot" class="navplot"></div>' : '<p class="empty">等待首个交易日 15:05 对账。未用示例数据填充。</p>'}
 ${table(
   "日期 分支 收益% 对上证pp 对沪深300pp 对科创50pp 违规 复核",
   rec.reviews
     .map((r, i) =>
       row(
         r.day,
         r.branch,
         value(r.ret),
         value(r.excess.sh000001),
         value(r.excess.sh000300),
         value(r.excess.sh000688),
         r.violations,
         `<button class="mini" onclick="showReview(${i})">归因</button>`,
       ),
     )
     .reverse()
     .join(""),
 )}</section>
 <section class="card box"><h2>逐笔核对</h2>${table("成交时间 代码 申请/成交 成交价 费用 计划版本 命中规则 证据", rec.fills.map((f, i) => row(f.stamp.slice(0, 19).replace("T", " "), esc(f.code), (f.requested || f.qty) + " / " + f.qty, f.px, f.fee, f.version || "—", esc(f.rule), `<button class="mini" onclick="inspect(auditRecord.fills[${i}])">查看</button>`)).join(""))}</section>
 <section class="card box"><div class="row"><h2>纪律库</h2>${tag("偏离记录 " + rec.violations.length, "amber")}</div>${table("来源日 事件 纪律 样本天数", [...rec.disciplines.map((d) => row(esc(d.day), esc(d.event), esc(d.text), d.samples)), ...S.discipline.map((x) => row(...x.map(esc), "原文"))].join(""))}
 ${rec.violations.map((x) => `<p class="reviewline">${esc(x.stamp + " " + x.code + " · " + x.why)}</p>`).join("")}<small>新增纪律只写入复盘，不直接改变盘中规则。下次盘前通过计划参数确认修订。</small></section>
 <section class="card"><h2>历史模板记录</h2>${table("版本 交易日 保存时间 依据", rec.plans.map(([i, d, t]) => row("v" + i, d, t, `<button class="mini" onclick="planLog(${i})">版本记录</button>`)).join(""))}</section>`;
  if (st.curve.length) {
    plot = echarts.init($("navplot"));
    plot.setOption({
      animation: false,
      tooltip: { trigger: "axis" },
      xAxis: { type: "category", data: st.curve.map((a) => a[0]) },
      yAxis: { scale: true },
      series: [
        {
          type: "line",
          data: st.curve.map((a) => a[1]),
          areaStyle: { opacity: 0.08 },
        },
      ],
    });
  }
}
async function planLog(i) {
  inspect(await api("version/" + i), "计划版本");
}
function showReview(i) {
  const r = auditRecord.reviews[i];
  detail(
    r.day + " · 归因",
    `<p>${esc(r.good)}</p><p>${esc(r.error)}</p>${table("股票 行业 持有收益 择时净收益 总贡献", r.attr.map((x) => row(...x.map((v) => value(v)))).join(""))}${table("场景 理论% 偏差pp", r.scenarios.map((x) => row(...x.map((v) => value(v)))).join(""))}<details><summary>未成交、行业归因及完整对账</summary><pre>${esc(JSON.stringify(r, null, 2))}</pre></details>`,
  );
}
function lesson() {
  modal(
    "记录复盘纪律",
    `<label>事件日<input type="date" id="lessonDay" value="${S.today}"></label><label>亏损或偏离事件<input id="incident" required minlength="2"></label><label>下一次如何处理<input id="lesson" required minlength="2"></label>`,
    async () => {
      await api("discipline", "POST", {
        day: $("lessonDay").value,
        event: $("incident").value,
        text: $("lesson").value,
      });
      await reviewPage();
    },
  );
}
async function autoPaper() {
  let flag = !S.handbook?.auto;
  if (
    !confirm(
      flag
        ? "仅启用 " +
            S.handbook.day +
            " 的本地条件模拟。按模拟可卖股数和现金分批，触及风险线会模拟卖出。确认开启？"
        : "关闭当日自动模拟？",
    )
  )
    return;
  await api("auto/" + flag, "POST");
  await sync();
  account();
}
function updateClock() {
  const clock = (timeZone) =>
    new Date().toLocaleTimeString("zh-CN", { timeZone, hour12: false });
  $("clocks").innerText =
    "北京 " +
    clock("Asia/Shanghai") +
    "　东京 " +
    clock("Asia/Tokyo") +
    "　纽约 " +
    clock("America/New_York");
}
updateClock();
setInterval(updateClock, 1000);

async function replayEvidence(t) {
  const a = await api("replay/241?day=" + replayDay);
  const f = await api("replay/" + a.times.indexOf(t) + "?day=" + replayDay);
  inspect(
    {
      时间: t,
      分支: f.branch,
      证据: f.q,
      判定: f.events,
      规则: f.plan,
      限制: "分钟抽样，不证明成交",
    },
    "回放信号",
  );
}
