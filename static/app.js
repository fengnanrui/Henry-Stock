const $ = (id) => document.getElementById(id),
  page = $("page"),
  dlg = $("dialog");
const names = [
  "实时盯盘",
  "全市场选股",
  "交易计划",
  "分时回放",
  "信号记录",
  "模拟账户",
  "每日研究",
  "复盘纪律",
  "离线演练",
  "行情设置",
  "买卖提示",
  "更多功能",
  "波段收益",
  "均线研究",
  "自动检查",
  "研究助手",
];
const icons = [
  "M3 3H10V13H3ZM14 3H21V9H14ZM3 17H10V21H3ZM14 13H21V21H14Z",
  "M3 18L9 11L13 15L21 5M15 5H21V11",
  "M6 3H18Q20 3 20 5V21H4V5Q4 3 6 3M8 8H16M8 12H16M8 16H13",
  "M4 10A9 9 0 1 1 6 18M4 4V10H10M12 7V12L15 14",
  "M5 16V10A7 7 0 0 1 19 10V16L21 18H3ZM10 21H14",
  "M3 6L16 3V6M3 6H21V21H3ZM21 11H15V16H21",
];
icons.push(
  "M3 4H21V20H3ZM7 9H17M7 13H12M7 16H15",
  "M3 20V13H7V20ZM10 20V8H14V20ZM17 20V3H21V20Z",
  "M3 3H21V21H3ZM9 7V17L17 12Z",
  "M3 6H21M3 12H21M3 18H21M7 3V9M16 9V15M10 15V21",
  "M3 16L9 9L13 13L21 4M15 4H21V10M3 20H21",
  "M4 4H10V10H4ZM14 4H20V10H14ZM4 14H10V20H4ZM14 14H20V20H14Z",
);
icons.push(
  "M3 20H21M6 16L10 10L14 13L21 4M15 4H21V10",
  "M3 8L12 3L21 8H3M5 11V17M12 11V17M19 11V17M3 21H21",
);
icons.push("M4 4H20V20H4ZM7 12H10L12 7L14 16L16 12H18");
icons.push("M3 4H21V17H11L6 21V17H3ZM7 9H17M7 13H13");
const markets = { CN: "A 股", HK: "港股", US: "美股" },
  curr = { CN: "CNY", HK: "HKD", US: "USD" };
const fmt = (n, d = 2) =>
  n == null
    ? "—"
    : Number(n).toLocaleString("en-US", {
        minimumFractionDigits: d,
        maximumFractionDigits: d,
      });
const pct = (n) =>
  n == null
    ? "—"
    : '<span class="' +
      (n > 0 ? "up" : n < 0 ? "down" : "") +
      '">' +
      (n > 0 ? "+" : "") +
      fmt(n) +
      "%</span>";
const hm = (n) =>
  n == null ? "—" : String(n).padStart(4, "0").replace(/(..)$/, ":$1");
const esc = (s) =>
  String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const tag = (s, c = "") => `<span class="tag ${c}">${s}</span>`;
const table = (heads, body) =>
  `<div class="scroll"><table><thead><tr>${heads
    .split(" ")
    .map((x) => "<th>" + x + "</th>")
    .join(
      "",
    )}</tr></thead><tbody>${body}</tbody></table>${body ? "" : '<div class="empty">暂无符合条件的记录</div>'}</div>`;
const row = (...a) =>
  "<tr>" + a.map((x) => "<td>" + x + "</td>").join("") + "</tr>";
let S,
  tab = 0,
  plot,
  timer,
  playing,
  frame = 241,
  replayDay = "sample",
  lastId,
  seq = 0,
  M = "ALL",
  busy = false;
function toast(s) {
  let o = $("toast");
  o.textContent = s;
  o.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (o.hidden = true), 3700);
}
async function api(url, method = "GET", data) {
  if (phone) return onPhone(url, method, data);
  const res = await fetch("/api/" + url, {
    method,
    headers: { "X-Desk": "local", "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const x = await res.json();
  if (!res.ok)
    throw Error(
      typeof x.detail === "string"
        ? x.detail
        : "参数有误，请核对日期、止损和区间上下限",
    );
  return x;
}
window.addEventListener("unhandledrejection", (e) => {
  toast(e.reason.message);
  console.error(e.reason);
});
function notify() {
  if (phone) return phone.monitor();
  if (!("Notification" in window))
    return toast("浏览器不支持系统通知，请查看信号记录");
  Notification.requestPermission().then((x) =>
    toast(
      x === "granted"
        ? "已开启，保持网页打开即可接收"
        : "通知未开启，可在浏览器设置中允许",
    ),
  );
}
function freshAlert(clock, stamp, session) {
  const now = Date.parse(clock);
  if (!Number.isFinite(now) ||
      !/^\d\d-\d\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(stamp)) return false;
  // The stored stamp is Beijing time. A US session can end on the next
  // Beijing date, even in the next year. Never use the browser's local year.
  const day = 86400000;
  const local = now + 8 * 3600000;
  const ymd = (t) => new Date(t).toISOString().slice(0, 10);
  for (const t of [local, local - day]) {
    const date = ymd(t);
    if (date.slice(5) !== stamp.slice(0, 5)) continue;
    if (session !== undefined && session !== date && session !== ymd(t - day)) return false;
    const age = now - Date.parse(date + "T" + stamp.slice(6) + "+08:00");
    return age >= 0 && age <= 30000;
  }
  return false;
}
async function sync() {
  while (busy) await new Promise((resolve) => setTimeout(resolve, 60));
  busy = true;
  try {
    S = await api("state");
    nasStatus9();
    const latest = S.log[0]?.[0] || 0;
    if (lastId != null && latest > lastId) {
      const batch = [];
      if (S.log.length < 100 || lastId >= S.log[S.log.length-1][0]-1) {
        batch.push(...S.log.filter(r=>r[0]>lastId).reverse()
          .map(([id, t, msg, , , day]) => [id, t, msg, day]));
      } else {
        let cursor = lastId;
        while (cursor < latest) {
          const part = await api("alerts/"+cursor+"/"+latest);
          if (!part.length || part.at(-1)[0]<=cursor) throw Error("提醒同步中断");
          batch.push(...part.map(([id, t, msg, , day]) => [id, t, msg, day]));
          cursor = part.at(-1)[0];
        }
      }
      // Keep only the latest direction per plan. Never replay old entry
      // notifications as actionable after sleep.
      const recent = new Map();
      for (const [id,t,msg,day] of batch) {
        const match = msg.match(/ (\S+) · (?:买入|卖出)观察 · /);
        const key = match ? match[1] : id;
        recent.delete(key);
        recent.set(key, [t,msg,day]);
      }
      const pending = [...recent.values()].filter(([t,,day]) => freshAlert(S.alertNow, t, day));
      const summary = "已同步 "+batch.length+" 条历史提醒，请查看信号记录";
      toast(pending.length ? pending.at(-1)[1] : summary);
      if (!phone && window.Notification?.permission==="granted") {
        for (const [t,msg] of (pending.length ? pending : [["提醒汇总",summary]])) {
          try { new Notification("观潮 · "+t,{body:msg}); }
          catch { $("bell").textContent="系统通知不可用"; }
        }
      }
    }
    lastId = latest;
    $("feed").innerHTML =
      `<i class="dot ${S.old ? "" : "on"}"></i>${S.old ? "行情暂停" : "最近同步"}　${S.stamp?.slice(5, 19).replace("T", " ") || "等待数据"} 北京时间`;
    $("markets").innerHTML = Object.keys(markets)
      .map(
        (m) =>
          `<div class="row"><span>${markets[m]}</span><span><i class="dot ${S.opened[m] ? "on" : ""}"></i>${S.opened[m] ? "交易中" : "休市"}</span></div>`,
      )
      .join("");
    $("bell").textContent = phone
      ? phone.active()
        ? "停止后台"
        : "后台监测"
      : window.Notification?.permission === "granted"
        ? "通知已开启"
        : "开启通知";
  } finally {
    busy = false;
  }
}
async function refresh() {
  $("refresh").disabled = true;
  try {
    await api("refresh", "POST");
    await sync();
    update();
    toast(paired9() ? "已请求同步 NAS" : S.old ? "数据源不可用，已暂停" : "已请求最新行情");
  } finally {
    $("refresh").disabled = false;
  }
}
function update() {
  if (tab === 14) healthPage();
  if ([0, 1, 2, 6, 10].includes(tab)) render7();
  if (tab === 9) providersPage();

  if (tab === 4) logs();
  if (tab === 5) account();
}
function go(i) {
  if (i === 8) {
    location.href = "/demo";
    return;
  }
  clearInterval(playing);
  playing = null;
  seq++;
  plot?.dispose();
  plot = null;
  tab = i;
  footnav(i);
  document.querySelector("h1").textContent = names[i];
  document.querySelector("nav").innerHTML = [
    10, 1, 0, 2, 6, 12, 4, 5, 7, 14, 15, 9, 3, 8, 13,
  ]
    .map(
      (j) =>
        `<button onclick="go(${j})" class="${j === i ? "active" : ""}"><svg viewBox="0 0 24 24"><path d="${icons[j]}"/></svg>${names[j]}</button>`,
    )
    .join("");
  page.innerHTML = "";

  if (i === 7) reviewPage();
  if (i === 15) expertPage();
  if (i === 11) hub();
  if (i === 12) wave7();
  if (i === 13) study6();

  if (i === 3) {
    if (S.hasReplay) {
      replayDay = S.replayDays[0];
      replay(241);
    } else
      page.innerHTML =
        '<div class="card"><h2>分时演练</h2><p>当日计划生效后自动记录每分钟首个有效快照，保留最近 20 个有记录的交易日。现可使用合成数据演练。</p><button class="primary" onclick="go(8)">进入离线演练</button></div>';
  }
  update();
  window.scrollTo(0, 0);
}
function chart(d) {
  const points = Object.entries(d.history),
    line = d.plan.line;
  const labels = points.map(([t]) => hm(t)),
    v = points.map(([, y]) => y);
  if (!points.length) {
    $("plot").innerHTML =
      '<div class="empty">暂无本日分时，可前往分时回放或离线演练</div>';
    return;
  }
  plot = echarts.init($("plot"));
  plot.setOption({
    animation: false,
    grid: { left: 4, top: 18, right: 15, bottom: 6, containLabel: true },
    tooltip: { trigger: "axis", confine: true },
    xAxis: {
      type: "category",
      data: labels,
      boundaryGap: false,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        color: "#8491a6",
        hideOverlap: true,
        showMaxLabel: true,
        interval: Math.max(0, Math.floor(v.length / 5) - 1),
      },
    },
    yAxis: {
      type: "value",
      scale: true,
      min: Math.floor(Math.min(...v, line) - 2),
      max: Math.ceil(Math.max(...v, line) + 2),
      splitLine: { lineStyle: { color: "#e9edf5", type: "dashed" } },
      axisLabel: { color: "#8491a6" },
    },
    series: [
      {
        type: "line",
        data: v,
        name: "上证指数",
        showSymbol: false,
        lineStyle: { width: 2 },
        color: "#3767f0",
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "#b6d1ff" },
            { offset: 1, color: "#ffffff0a" },
          ]),
        },
        markLine: {
          silent: true,
          symbol: "none",
          label: { show: false },
          lineStyle: { color: "#de9334", width: 1.6 },
          data: [{ yAxis: line }],
        },
      },
    ],
  });
}
window.addEventListener("resize", () => plot?.resize());
function checks(a) {
  return a
    .map(
      (c) =>
        `<div class="row check"><span>${c.label}</span><b class="${c.ok == null ? "amber" : c.ok ? "good" : "bad"}">${c.ok == null ? "— 缺数据" : (c.ok ? "✓ " : "× ") + c.value}</b></div>`,
    )
    .join("");
}
function dashboard(d, rev = false) {
  let q = d.q,
    p = d.plan,
    b = d.branch,
    s = q.sh000001,
    side = b === "守住" || b === "破位";
  let hint = d.at
    ? hm(d.at) + " 确认 · " + (b === "守住" ? "43% → 最高 48%" : "43% → 34%")
    : "09:45 – 10:15 连续观察 15 分钟";
  window.reportFrame = rev ? q : null;
  const metrics = [
    ["创业板指", "sz399006", "风控线 " + p.growth, (x) => x >= p.growth],
    ["科创 50", "sh000688", "风控线 " + p.star, (x) => x >= p.star],
    ["上证指数", "sh000001", "分支线 " + p.line, (x) => x > p.line],
    ["跌停家数", "down", "上限 " + p.limit + " 家", (x) => x <= p.limit],
    [
      "两市成交额",
      "amount",
      "累计门槛 " + fmt(p.amount / 10000) + " 万亿",
      (x) => x >= p.amount,
    ],
  ];
  const liveOK = !rev && d.enabled;
  const eventlog = rev
    ? d.log.slice().reverse()
    : S.log.slice(0, 4).map((x) => ({ time: x[1], msg: x[2], id: x[4] }));
  const header = rev
    ? ""
    : `<div class="toolbar"><h2>国产替代主线　${tag(p.day + " 计划", "blue")}</h2>${tag(liveOK ? "监测中" : S.old ? "行情暂停" : p.day !== S.today ? "非计划日" : "休市复核", liveOK ? "good" : "")}<button class="link" onclick="go(2)">编辑计划　→</button></div>`;
  const status = rev
    ? "历史分钟快照"
    : S.old
      ? "连接中断 · 快照仅供查看"
      : p.day !== S.today
        ? "非计划日 · 不产生计划提醒"
        : liveOK
          ? "监测中 · 仅提醒"
          : S.opened.CN
            ? "等待有效指数报价"
            : "休市 · 仅展示条件";
  const open = Array.from(document.querySelectorAll("details[open]")).map(
    (x) => x.id,
  );
  plot?.dispose();
  plot = null;
  const out = rev ? $("review") : page;
  out.innerHTML =
    header +
    (!rev
      ? `<div class="row note box"><span>${esc(d.phase)} · 竞价预判 ${d.auction?.final ? (d.auction.final.px > p.line ? "守住" : "破位") : "待有效报价"}</span><span>执行版 v${S.version || "—"} · ${S.autoDay === p.day ? "自动模拟开启" : "仅提醒"}</span></div>`
      : "") +
    (!rev && p.day !== S.today
      ? '<div class="banner warn">今天没有生效的 A 股计划。可在「交易计划」按收盘生成草案，复核后保存。港美股和自设区间独立运行。</div>'
      : "") +
    `<div class="metrics">${metrics.map(([n, k, l, fn]) => `<div class="metric" onclick="inspect({项目:'${n}',输入:${rev ? "reportFrame" : "S.q"},时间:'${rev ? hm(d.t) : S.stamp}',来源:'多源快照 / 东财跌停池',行情:${rev ? "null" : "S.rows['" + k + "']"}})"><div class="row">${n}<span class="${q[k] == null ? "amber" : fn(q[k]) ? "good" : "bad"}">${q[k] == null ? "缺失" : fn(q[k]) ? "✓" : "!"}</span></div><div class="value">${k === "sector" ? pct(q[k]) : q[k] == null ? "—" : k === "amount" ? fmt(q[k] / 10000, 3) + ' <span class="sub">万亿</span>' : fmt(q[k], k === "down" ? 0 : 2)}</div><small>${l}</small><small>${q[k] == null ? "等待数据" : fn(q[k]) ? "条件满足" : { sh000001: "复核破位", sz399006: "暂停新增", sh000688: "复核减半", down: "控制仓位", amount: "等待放量" }[k]}</small></div>`).join("")}</div>
 <div class="grid"><section class="card"><div class="row"><h2>上证指数　<small>000001.SH</small></h2><span class="legend">分支线 ${p.line}</span></div>
 <div class="hero"><b>${fmt(s)}</b>${s == null ? "" : `<span class="${s >= p.line ? "up" : "down"}">较分支线 ${s > p.line ? "+" : ""}${fmt(s - p.line)} 点</span>`}</div>
 <div id="plot"></div><div class="row note"><span>${status}</span><span>分时截至 ${hm(Object.keys(d.history).at(-1))}</span></div></section>
 <section class="card"><div class="row"><h2>分支与执行窗口</h2>${tag(b, side ? (b === "守住" ? "blue" : "amber") : "")}</div>
 <p class="muted">${hint}</p><div class="timeline">${d.windows.map((w) => `<div class="rule ${w.status === "已触发" ? "lit" : ""}"><div class="row"><b>${w.title}</b>${tag(w.status, w.status === "已触发" ? "good" : w.status === "未满足" ? "amber" : "")}</div><small>${hm(w.start)} – ${hm(w.end)}　${w.desc}</small>${w.checks.length ? `<details id="${w.key}"><summary>查看此刻条件</summary>${checks(w.checks)}</details>` : ""}</div>`).join("")}</div></section></div>
 <div class="grid"><section class="card"><div class="row"><h2>开仓条件核对</h2>${tag(d.checks.filter((c) => c.ok).length + " / " + d.checks.length + " 满足")}</div><div class="checks">${checks(d.checks)}</div><p class="note">还需满足分支、时间与个股条件。缺项不触发，窗口结束后仅供复核。</p></section>
 <section class="card"><div class="row"><h2>${rev ? "回放信号" : "最近信号"}</h2>${rev ? tag("历史", "amber") : '<button class="link" onclick="go(4)">全部 →</button>'}</div>
 ${eventlog.map((r) => `<div class="log"><time>${r.time || hm(r.t)}</time>${esc(r.msg)}${r.id ? `<button class="link" onclick="evidence(${r.id})">理由</button>` : rev ? `<button class="link" onclick="replayEvidence(${r.t})">理由</button>` : ""}</div>`).join("") || '<div class="empty">暂无在线信号</div>'}
 ${rev ? "" : '<button class="link" onclick="go(3)">查看分时回放 →</button>'}</section></div>
 <section class="card"><div class="row"><h2>计划标的</h2><small>文档参考权重 · 单只上限 12% · 与模拟账户独立</small></div>
 ${table(
   "名称 代码 当前价 原仓位 破位 守住上限 止损 目标 状态",
   Object.entries(d.book)
     .map(([k, [name, a, x, base]]) => {
       const [lo, hi] = p.stops[k],
         v = q[k];
       return row(
         "<b>" + name + "</b>",
         k,
         fmt(v),
         a + "%",
         x + "%",
         (a || (k === "sz002371" ? 3 : 2)) + "%",
         fmt(lo),
         fmt(hi),
         v == null
           ? "—"
           : v <= lo
             ? tag("触及止损", "bad")
             : v >= hi
               ? tag("触及目标", "good")
               : tag(a ? "观察" : "候选"),
       );
     })
     .join(""),
 )}</section>
 <footer>多源行情 · 东方财富板块与跌停池 · 数据可能延迟或缺失。所有信号仅供研究，应用不会向券商发送订单。</footer>`;
  open.forEach((id) => {
    if ($(id)) $(id).open = true;
  });
  chart(d);
}
async function replay(i) {
  const version = ++seq,
    d = await api("replay/" + i + "?day=" + replayDay);
  if (version !== seq || tab !== 3) return;
  frame = Math.min(i, d.times.length - 1);
  if (!$("review"))
    page.innerHTML = `<div class="slider card flex"><select onchange="clearInterval(playing);playing=null;replayDay=this.value;page.innerHTML='';replay(241)">${S.replayDays.map((day) => `<option value="${day}" ${day === replayDay ? "selected" : ""}>${day === "sample" ? "12 月 16 日原版" : day}</option>`).join("")}</select><b id="when"></b><button onclick="play()" id="play">播放</button><input type="range" min="0" max="${d.times.length - 1}" id="time" oninput="replay(+this.value)">${[
      945, 1045, 1345, 1449, 1500,
    ]
      .filter((t) => d.times.includes(t))
      .map(
        (t) =>
          `<button class="mini" onclick="replay(${d.times.indexOf(t)})">${hm(t)}</button>`,
      )
      .join(
        "",
      )}</div><p class="banner warn">${replayDay === "sample" ? "原计划回放，跌停家数仅有收盘值，首笔成交未知。" : "本机留存 · 各分钟首个有效快照，缺失分钟不插值。"}回放信号不会进入模拟账户或在线记录。</p><div id="review"></div>`;
  $("when").textContent = hm(d.t);
  $("time").value = frame;
  dashboard(d, true);
}
function play() {
  if (playing) {
    clearInterval(playing);
    playing = null;
    $("play").textContent = "播放";
    return;
  }
  if (frame >= +$("time").max) frame = -1;
  $("play").textContent = "暂停";
  playing = setInterval(
    () => (frame >= +$("time").max ? play() : replay(frame + 1)),
    400,
  );
}
function actions(k) {
  return `<button class="mini" onclick="item7('${k}')">提示</button> <button class="mini" onclick="alertRule('${k}')">提醒</button> <button class="mini blue" onclick="order('${k}')">模拟</button>`;
}
function modal(title, html, onSubmit, btn = "保存") {
  dlg.innerHTML = `<form><h2>${title}</h2>${html}<p class="bad" id="err"></p><div class="row" style="margin-top:20px"><button type="button" onclick="dlg.close()">取消</button><button id="submit" class="primary">${btn}</button></div></form>`;
  dlg.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    $("submit").disabled = true;
    try {
      await onSubmit();
      dlg.close();
      await sync();
      update();
    } catch (ex) {
      $("err").textContent = ex.message;
    } finally {
      $("submit").disabled = false;
    }
  };
  dlg.showModal();
}
function add() {
  modal(
    "扩充观察池",
    '<p class="note">输入市场前缀和代码，例如 sh600036、sz000001</p><input required id="code" placeholder="股票代码">',
    async () => {
      const v = $("code").value.trim(),
        k = v.slice(0, 2).toLowerCase() + v.slice(2).toUpperCase();
      if (!/^(sh6|sz[03])\d{5}$/.test(k)) throw Error("请输入沪深 A 股代码");
      await api("add/" + encodeURIComponent(k), "POST");
      screen7 = "all";
    },
    "添加",
  );
}
function num(k, name, v) {
  return `<label>${name}<input type="number" required step="any" id="${k}" value="${v}"></label>`;
}
function alertRule(k, defaults) {
  let r = S.rows[k],
    a = S.rules[k] || defaults;
  if (!r) return toast("暂无报价");
  modal(
    esc(r.name) + " · 区间提醒",
    `<p>最近价 ${r.px} ${curr[r.market]}</p><div class="form">${num("lo", "下沿", a?.lo ?? r.px)}${num("hi", "上沿", a?.hi ?? +(r.px * 1.015).toFixed(3))}<label>判断<select id="kind">${Object.entries(
      {
        range: "区间",
        above: "达到下沿以上",
        below: "达到上沿以下",
        time: "仅时间窗",
      },
    )
      .map(
        ([k, v]) =>
          `<option value="${k}" ${k === a?.kind ? "selected" : ""}>${v}</option>`,
      )
      .join(
        "",
      )}</select></label><label>等级<select id="level">${["黄", "橙", "红"].map((v) => `<option ${v === a?.level ? "selected" : ""}>${v}</option>`).join("")}</select></label>${num("from", "开始 HHMM", a?.start ?? 930) + num("until", "结束 HHMM", a?.end ?? (r.market === "CN" ? 1500 : 1600)) + num("hold", "连续分钟", a?.minutes ?? 0)}</div><p class="note">使用交易所当地时间，午休静默。0 分钟即时判断，重新进入间隔至少 5 分钟。</p>`,
    async () => {
      if (phone) phone.permit();
      await api("rule/" + k, "PUT", {
        lo: +$("lo").value,
        hi: +$("hi").value,
        level: $("level").value,
        kind: $("kind").value,
        start: +$("from").value,
        end: +$("until").value,
        minutes: +$("hold").value,
      });
      toast("已保存提醒 · " + r.name);
    },
  );
}
function order(k, side = "buy") {
  const r = S.rows[k],
    nonce = crypto.randomUUID();
  modal(
    "模拟成交 · " + esc(r.name),
    `<p class="banner warn">使用快照价 ${r.px} ${curr[r.market]}，报价时间 ${r.stamp.slice(0, 19).replace("T", " ")}。只在有效交易时段模拟，不向券商下单。</p><div class="form"><label>方向<br><select id="side"><option value="buy">买入</option><option value="sell" ${side === "sell" ? "selected" : ""}>卖出</option></select></label>${num("qty", "数量（股）", r.market === "CN" ? 100 : 1)}</div><p>可用 ${fmt(S.account.cash[r.market])} · 已持 ${S.account.pos[k]?.qty || 0} 股</p><p class="note">A 股含模拟费用与滑点，单次最多 1000 股。港美股为简化模型。</p>`,
    async () => {
      const req = {
        nonce,
        code: k,
        qty: +$("qty").value,
        price: r.px,
        side: $("side").value,
      };
      let result;
      try {
        result = await api("paper", "POST", req);
      } catch (e) {
        if (!e.message.includes("偏离计划")) throw e;
        const reason = prompt("本次操作偏离计划，将记录纪律违背。请输入原因");
        if (!reason || !confirm("确认偏离并录入模拟账户？")) return;
        result = await api("paper", "POST", { ...req, reason, confirm: true });
      }
      toast(
        result.qty
          ? "已模拟成交 " + Math.abs(result.qty) + " 股，费用 " + result.fee
          : "已记入模拟账户",
      );
    },
    "确认模拟成交",
  );
}
async function remove(k) {
  await api("rule/" + k, "DELETE");
  await sync();
  if (tab === 4) logs();
}
async function olderAlerts(before){
  const rows=await api("history/"+before);
  dlg.innerHTML=`<div class="row"><h2>更早的信号</h2><button class="link" onclick="dlg.close()">关闭</button></div>
    ${rows.map(([id,t,msg])=>`<div class="log"><time>${esc(t)}</time>${esc(msg)}</div>`).join("")||"已到最早记录"}
    ${rows.length===100?`<button onclick="olderAlerts(${rows.at(-1)[0]})">继续查看</button>`:""}`;
  if(!dlg.open)dlg.showModal();
  dlg.scrollTop=0;
}
function logs() {
  page.innerHTML = `<div class="grid"><div class="card"><h2>在线信号 · 最近 100 条</h2>${S.log.length===100?`<button class="link" onclick="olderAlerts(${S.log.at(-1)[0]})">查看更早记录</button>`:""}${S.delivery?.pending ? `<p class="banner warn">系统通知受阻 · ${S.delivery.pending} 条待汇总，检查通知权限及交易提示通道。</p>` : ""}<p class="note">北京时间 · 本地服务运行时记录，手册条件持续有效时每 5 分钟提示，确认后停止。网页打开且已授权时弹出系统通知。</p>${S.log.map(([i, t, m, l, k]) => `<div class="log"><time>${t}</time><i class="badge ${l || ""}"></i>${esc(m)}${k ? `<button class="link" onclick="evidence(${k})">理由</button>` : ""}</div>`).join("") || '<div class="empty">暂无在线信号，回放记录单独展示</div>'}</div>
 <div class="card"><div class="row"><h2>自设区间</h2><button class="link" onclick="go(1)">添加 →</button></div>${
   Object.entries(S.rules)
     .map(
       ([k, v]) =>
         `<div class="row rule"><div>${esc(S.rows[k]?.name || k)}<small>${v.lo} – ${v.hi}</small></div><button class="mini" onclick="alertRule('${k}')">修改</button><button class="mini" onclick="remove('${k}')">移除</button></div>`,
     )
     .join("") || '<p class="note">在选股列表中点击「提醒」设置价格区间。</p>'
 }</div></div>`;
}
function account() {
  const a = S.account;
  page.innerHTML = `<div class="toolbar"><h2>独立账本 · ${S.handbook?.day || S.today}</h2><button onclick="go(7)">归因与成交核对</button><button onclick="autoPaper()">${S.handbook?.auto ? "停用条件模拟" : "启用当日条件模拟"}</button></div><div class="cash box">${Object.keys(
    markets,
  )
    .map(
      (m) =>
        `<div class="card"><small>${markets[m]} · 模拟可用 ${curr[m]}</small><div class="value">${fmt(a.cash[m])}</div></div>`,
    )
    .join("")}</div>
 <div class="card box"><div class="row"><h2>模拟持仓</h2><button class="primary" onclick="go(1)">选股交易 →</button></div>
 ${table(
   "标的 股数 成本 现价 浮动盈亏 操作",
   Object.entries(a.pos)
     .filter(([, x]) => x.qty)
     .map(([k, x]) => {
       let r = S.rows[k];
       return row(
         esc(r?.name || k) + " " + k,
         x.qty,
         fmt(x.cost, 3),
         fmt(r?.px, 3),
         r ? fmt((r.px - x.cost) * x.qty) + " " + curr[r.market] : "—",
         r ? actions(k) : "—",
       );
     })
     .join(""),
 )}</div>
 <div class="card"><h2>模拟成交流水</h2>${table("记录时间（北京） 股票 方向 股数 价格 报价时间（市场当地）", a.fills.map(([t, k, n, p, src]) => row(t.slice(0, 19).replace("T", " "), k, n > 0 ? "买入" : "卖出", Math.abs(n), p, src.slice(0, 19).replace("T", " "))).join(""))}</div><footer>A 股简化限价与分笔，计模拟费用及滑点，无盘口排队。初始资金分别为人民币 100 万、港币 100 万、美元 10 万。文档参考权重未导入账户。</footer>`;
}
async function start() {
  try {
    await sync();
  } catch (e) {
    page.innerHTML =
      '<section class="card"><h2>暂未连接</h2><p>' +
      esc(e.message) +
      '</p><button onclick="location.reload()">重新连接</button></section>';
    return;
  }
  go(10);
  let polling = false;
  setInterval(async () => {
    if (polling) return;
    polling = true;
    try {
      const tick = await api("tick");
      if (phone)
        $("bell").textContent = phone.active() ? "停止后台" : "后台监测";
      if (
        S?.nas?.revision === tick.nas?.revision &&
        S?.nas?.stale === tick.nas?.stale &&
        S?.planRev === tick.planRev &&
        S?.universe?.rev === tick.universe &&
        S?.v1?.rev === tick.v1rev &&
        S?.stamp === tick.stamp &&
        tick.old === false &&
        tick.revision === S.inspection?.revision &&
        lastId === tick.last &&
        S.version === tick.version &&
        Date.now() - new Date(S.stamp) < 11000
      )
        return;
      await sync();
      if (!dlg.open) update();
      else if (dlg.querySelector("[data-live-plan]")) refreshDetails82();
    } catch (err) {
      $("feed").textContent = "本地服务断开 · 数据已暂停";
      if ([0, 1, 9, 10, 14].includes(tab))
        page.innerHTML = '<p class="banner warn">已断开，请检查本地服务。</p>';
    } finally {
      polling = false;
    }
  }, 850);
}
window.addEventListener("DOMContentLoaded", start);
