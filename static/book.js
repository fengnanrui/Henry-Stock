let focus7 = "all",
  screen7 = "all",
  size7 = 10,
  sort7 = "net",
  hides7 = new Set(JSON.parse(localStorage.getItem("hidden7") || "[]")),
  stars7 = new Set(JSON.parse(localStorage.getItem("star7") || "[]"));
const book7 = () => S.handbook,
  yes7 = (x) => (x == null ? "待核" : x ? "通过" : "未过");
const button7 = (name, code, style = "") =>
  `<button class="${style}" onclick="${code}">${name}</button>`;
const nav7 = (n, i) => button7(n, "go(" + i + ")", "link");
const box7 = (title, body, extra = "") =>
  `<section class="card card70"><div class="row head70"><h2>${title}</h2>${extra}</div>${body}</section>`;
const tile7 = (label, val, sub = "") =>
  `<div><small>${label}</small><strong>${val}</strong><small>${sub}</small></div>`;
const tabs7 = (keys, val, fn) =>
  `<div class="tabs70">${Object.entries(keys)
    .map(([k, n]) =>
      button7(n, fn + "('" + k + "')", k === val ? "chosen" : ""),
    )
    .join("")}</div>`;
function line7(arr, wide = false) {
  const a = arr.filter(Number.isFinite);
  if (a.length < 2)
    return '<small class="nospark">采样中 · ' + a.length + " 点</small>";
  const w = wide ? 600 : 154,
    h = wide ? 140 : 40,
    m = Math.min(...a, 0),
    top = Math.max(...a, 0),
    r = top - m || 1,
    y = (n) => (((top - n) * (h - 8)) / r + 4).toFixed(1),
    points = a
      .map((n, i) => ((w * i) / (a.length - 1)).toFixed(1) + "," + y(n))
      .join(" "),
    col = a.at(-1) > 0 ? "#dc4343" : "#088469";
  return `<svg class="spark70 ${wide ? "large" : ""}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><line x1="0" x2="${w}" y1="${y(0)}" y2="${y(0)}" stroke="#b7c8d8" stroke-dasharray="4 4"/><polygon points="0,${y(0)} ${points} ${w},${y(0)}" fill="${col}" opacity=".08"/><polyline points="${points}" fill="none" stroke="${col}" stroke-width="${wide ? 2.2 : 1.6}" vector-effect="non-scaling-stroke"/></svg>`;
}
function capital71(b) {
  const now = b.stamp.slice(0, 10),
    time = b.stamp.slice(11, 16);
  const day = b.day === now && time >= "09:30" ? now : b.prior;
  const needed = b.items,
    groups = {},
    missing = [],
    alt = [],
    cache = [];
  for (const x of needed) {
    if (!x.confirmed || S.old) cache.push(x.code);
    else if (!Number.isFinite(x.flow) || x.flowStamp?.slice(0, 10) !== day)
      missing.push(x.code);
    else if (x.flowSource === "新浪 R0 备选") alt.push(x.code);
    else groups[x.flowSource] = (groups[x.flowSource] || 0) + 1;
  }
  const n = Object.values(groups).reduce((a, b) => a + b, 0);
  return {
    day,
    n,
    all: needed.length,
    groups,
    missing,
    alt,
    cache,
    title:
      day !== now || time >= "15:00"
        ? "收盘主力"
        : time >= "11:30" && time < "13:00"
          ? "午间主力"
          : "分时主力",
  };
}
function flowPanel71(b) {
  if (!b) return "";
  const f = capital71(b),
    names = (a) => a.map((k) => esc(k)).join("、");
  return box7(
    "个股资金 · " + f.day,
    `<div class="tiles70">${tile7(f.title, f.n + " / " + f.all)}${tile7("仅 R0 参考", f.alt.length + " 只")}${tile7("待核或缓存", f.missing.length + f.cache.length + " 只")}</div><p class="note">${
      Object.entries(f.groups)
        .map(([k, v]) => esc(k) + " " + v + " 只")
        .join("　") || "暂无确认数据"
    }</p>
 ${[
   ["待核", f.missing],
   ["缓存或未确认", f.cache],
   ["仅供观察", f.alt],
 ]
   .filter(([k, a]) => a.length)
   .map(([k, a]) => '<p class="note">' + k + "　" + names(a) + "</p>")
   .join("")}
 <p class="note">按股票逐只补采。盘中优先东财批量，缺项查腾讯分时及东财分时。日资金先查腾讯，再查证券之星和东财。净额口径因来源而异，仅采用一条，不相加。过期、缺失或仅有 R0 时不生成买点。</p>${b.capitalError ? '<p class="note">资金重试中 · ' + esc(b.capitalError) + "</p>" : ""}`,
    button7("补采缺项", "act7({kind:'retry'})", "link"),
  );
}
function planHead7(b) {
  const f = capital71(b);

  const notes = b.missed
    ? "未取得有效定档快照，今日不补开新仓"
    : b.daytype === "防守日"
      ? "暂停新开仓，核对风险与可卖余额"
      : b.daytype === "观望日"
        ? "暂不开新仓，保留观察与退出提醒"
        : b.daytype === "换结构日"
          ? "总仓不增加，先减再买"
          : "仅在执行窗口核对买点";
  return `<section class="lead70"><div class="row"><div><small>${b.day}　${b.missed ? "错过竞价 · 暂停新开仓" : b.locked ? "09:25 已定档" : "自动计划 · 暂定"}</small><h2>${b.daytype} <span>${b.phase}</span></h2></div>${button7("查看计划　›", "go(2)")}</div><div>${notes}</div>
 <div class="tiles70">${tile7("上证 MA20 / 手动线", fmt(b.line))}${tile7("初筛观察", b.passed + " / " + b.items.length, "含 R0 备选 " + b.items.filter((x) => x.passed && x.confirmed && x.flowSource === "新浪 R0 备选").length + " 只")}${tile7("持仓止损风险", fmt(b.risk.used) + "%", "预算 2%")}</div>
 <div class="flow71" id="funds71">${f.title} ${f.n}/${f.all}　${f.day}　${button7("资金来源 ›", "go(9)", "link")}</div>
 <small>${b.issue ? esc(b.issue) + " · " : ""}${b.day.startsWith("2027") ? "2027 节假日预排 · 以交易所公告为准 · " : ""}基准 ${b.prior}　生成 ${b.stamp.slice(11, 19)}　${b.branch}</small></section>`;
}
function questions7(b) {
  const v = b.breadth,
    w = b.answers;
  const data = [
    [
      "外盘同向",
      b.spread == null ? "缺当期指数" : "极差 " + fmt(b.spread) + " 个百分点",
    ],
    ["A50 安全垫", fmt(b.anchor) + " · " + fmt(b.gap) + "%"],
    ["情绪扩散", v.day ? v.up + " 涨停 / " + v.down + " 跌停" : "等市场统计"],
    ["连续主线", w[3] ? "已复核行业证据" : "待核连续主力及产业依据"],
    ["强势候选", b.passed + " 只过筛 · 至少 2 只"],
    ["盈亏比", "过筛标的中至少一只 ≥ 3"],
  ];
  return box7(
    "开盘六问",
    `<div class="q70">${data.map(([k, v], i) => `<div><i>0${i + 1}</i><div><b>${k}</b><small>${esc(v)}</small></div>${tag(yes7(w[i]), w[i] ? "ok70" : w[i] == null ? "hold70" : "")}</div>`).join("")}</div><p class="note">A50 按上一交易日上证收盘与期货涨跌幅估算。09:25 后锁定日型，盘中跌破防线只向防守切换。</p>`,
    button7("核对主线", "proof7()", "link"),
  );
}
function active7(b) {
  const stale=b.risk?.positions?.filter(p=>p.fresh===false).map(p=>esc(p.code))||[];
  const warning = (S.opened.CN&&b.risk?.indexOK===false?'<p class="banner warn">指数报价异常 · 暂停新开仓，独立核验持仓价格。</p>':"")+
    (stale.length?`<p class="banner warn">持仓报价失效，暂不能核验止损 · ${stale.join("、")}</p>`:"");
  return warning + (b.actions.length
    ? `<section class="alerts70"><div class="row"><b>分支与执行窗口　${b.branch} · ${b.phase}</b>${nav7("信号记录", 4)}</div>${b.actions.map((x) => `<article><b>${esc(x.name)}　${x.side === "buy" ? "买入" : x.side === "watch" ? "观察" : "卖出"} · ${x.why}</b><p>现价 ${fmt(x.px)}　止损 ${fmt(x.stop)}　目标 ${fmt(x.goal)}　${x.qty ? x.qty + " 股" : x.side === "watch" ? "自定条件 · 无模拟持仓" : "T+1 暂不可卖"}</p>${x.blocked ? esc(x.blocked) : ""}${x.qty ? button7("模拟核对", "order('" + x.code + "','" + x.side + "')") : ""} ${x.ack ? tag("已读") : button7("停止本次提醒", "act7({kind:'ack',id:'" + x.id + "'})", "primary")}</article>`).join("")}</section>`
    : "");
}
const verified7 = (x) => x.confirmed && !S.old;
function picks7(b, items) {
  return items.length
    ? `<div class="list70">${items.map((x) => `<button onclick="item7('${x.code}')"><div><b>${esc(x.name)}</b><small>${x.code} · ${x.imported ? "自定计划" : x.flowSource === "新浪 R0 备选" ? "R0 备选" : esc(b.sectors[x.sector]?.name || "行业待核")}</small></div><div><b>${fmt(x.px)}</b><small>${pct(x.change)}</small></div><div><b>${verified7(x) ? x.tests.filter(Boolean).length + " / 7" : x.px ? "缓存" : "待采集"}</b><small>${!verified7(x) ? "暂停判断" : x.passed ? (x.rr >= 3 ? "盈亏比 " + fmt(x.rr) : "盈亏比不足") : esc(b.filters[x.tests.findIndex((z) => !z)])}</small></div><em>›</em></button>`).join("")}</div>`
    : '<div class="empty">本组暂无标的</div>';
}
function item7(k) {
  const b = book7(),
    x = b.items.find((x) => x.code === k);
  if (!x) return;
  const detail = [
    pct(x.change),
    fmt(x.flow, 4) +
      " 亿 · " +
      esc(x.flowSource) +
      " " +
      esc((x.flowStamp || "").slice(0, 19).replace("T", " ")),
    pct(x.change),
    fmt(x.rsi),
    fmt(x.px) + " / " + fmt(x.ma),
    fmt(x.turn) + "%",
    fmt(x.cap) + " 亿 · PE " + fmt(x.pe),
  ];
  dlg.innerHTML = `<div class="row"><h2>${esc(x.name)}　${k}</h2>${button7("关闭", "dlg.close()")}</div><p>${esc(feedTitles[x.source] || x.source)}　${x.stamp.slice(0, 19).replace("T", " ")}　${verified7(x) ? "" : "未确认 · 暂停判断"}</p>
 ${table("筛选条件 数据 判定", x.tests.map((v, i) => row(b.filters[i], detail[i], tag(yes7(v), v ? "ok70" : "hold70"))).join(""))}
 <p>${x.flowSource === "新浪 R0 备选" ? "R0 参考强度" : "主力强度"} ${fmt(x.intensity, 3)}%</p>
 <div class="tiles70">${tile7("参考价", fmt(x.entry))}${tile7("止损", fmt(x.stop))}${tile7("目标", fmt(x.goal))}</div>
 <p>盈亏比 ${x.rr ? fmt(x.rr) : "无有效空间"}　·　${esc(b.sectors[x.sector]?.name || "行业待核")} ${x.grade} 级</p>
 <p class="note">默认用近 60 根历史高点测算上方空间。还须核对减持与质押、商誉、估值、营收趋势、订单及筹码。候选不等于触发。</p>
 <div class="tabs70">${b.discovery?.selected.includes(k) ? button7("加入自选","keep81('"+k+"')","primary") : ""}${button7("编辑计划", "dlg.close();edit7('" + k + "')")}${S.rows[k] ? button7("设提醒", "dlg.close();alertRule('" + k + "')") + button7("模拟交易", "dlg.close();order('" + k + "')") : ""}${button7("加入盯盘", "pin7('" + k + "');dlg.close();go(0)")}</div>`;
  dlg.showModal();
}
function choose7(f) {
  focus7 = f;
  render7();
}
function filter7(f) {
  screen7 = f;
  render7();
}
function front7(b) {
  const all = b.items,
    sold = b.risk.positions.map((x) => x.code),
    buy = (x) => x.passed || x.imported,
    sell = (x) => sold.includes(x.code);
  const items = all.filter((x) =>
    focus7 === "all"
      ? buy(x) || sell(x)
      : focus7 === "buy"
        ? buy(x)
        : focus7 === "sell"
          ? sell(x)
          : !buy(x) && !sell(x),
  );
  return (
    world82('home') +
    active7(b) +
    planHead7(b) +
    `<div class="quick70">${[
      ["自动检查", 14],
      ["波段收益", 12],
      ["交易计划", 2],
      ["研究助手", 15],
    ]
      .map(([n, i]) => button7(symbol(i) + n, "go(" + i + ")"))
      .join("")}</div>
 <div class="columns70"><div>${box7("A 股执行清单", tabs7({ all: "重点", buy: "买入观察", sell: "卖出提醒", wait: "暂不操作" }, focus7, "choose7") + picks7(b, items.slice(0, 12)) + `<p class="note">${b.actions.length ? "已触发条件置顶。" : "当前没有有效触发。"}仅模拟持仓产生持仓类卖出提醒。未触发不推送。</p>`, nav7("全部选股", 1))}</div>${questions7(b)}</div>`
  );
}
function autoPicks81(b, compact = false) {
  const d = b.discovery;
  if (!d) return "";
  const selected = d.selected || [];
  const list = (S.old ? [] : d.leaders).map(k=>b.items.find(x=>x.code===k)).filter(Boolean);
  const title = compact ? "自动选股 · 池外精选" : "沪深补充 · 手册七项复核";
  const info = d.stale || S.old ? "行情或扫描已过期，暂不排名" :
    d.auction ? "竞价期间保留盘前结果" : !d.complete ? "榜单不完整，仅展示已核实的候选" :
    "已扫描至涨幅门槛";
  const action = compact ? nav7("查看选股",1) :
    (d.running ? tag("扫描中","blue") : button7("重新扫描","rescan81()","primary"));
  const cards=list.slice(0,compact ? 3:5).map((x,i)=>`
    <button class="candidate81" onclick="item7('${x.code}')">
      <span class="rank81">${i+1}</span>
      <span><b>${esc(x.name)}</b><small>${x.code} · ${pct(x.change)}</small></span>
      <span><b>净入 ${fmt(x.flow,2)} 亿</b><small>主力强度 ${fmt(x.intensity,3)}%</small></span>
      <span class="metric81"><b>RSI6　${fmt(x.rsi,1)}</b><small>${x.rr>=3?"盈亏比 "+fmt(x.rr):"盈亏比不足"} · ${esc(b.sectors[x.sector]?.name || "行业待核")}</small></span>
      <span class="chev81">›</span>
    </button>`).join("");
  const hint = d.stale || S.old ? info : !selected.length ? "本轮暂无新的池外候选" :
    "暂时没有通过七项条件的池外股" + (d.pending ? "，还有 "+d.pending+" 只缺少数据" : "");
  const stats=`<div class="tiles70 stats81">${tile7("涨幅榜读取",d.read||0,(d.pages||0)+" 页 · 去重")}${tile7("行情初筛",d.eligible||0,"涨幅、换手、市值等")}${tile7("池外深查",selected.length,"待补 "+(d.pending||0)+" 只")}${tile7("自动通过",S.old?"—":d.passed,"七项通过 · 排除 R0")}</div>`;
  return box7(title,`
    ${compact ? "" : stats}
    <div class="auto-meta81"><span>${esc((d.at||"").slice(5,19).replace("T"," "))}　${esc(info)}${b.phase==="午间核对"?" · 资金取 11:29–11:30 快照":""}</span>
    ${compact ? "" : button7("看池外明细","filter7('auto');document.getElementById('pool81')?.scrollIntoView()","link")}</div>
    <div class="auto-list81">${cards || '<p class="note">'+esc(hint)+'</p>'}</div>
    <p class="note">${compact ? "自动发现的观察候选，未改动已定档计划。" :
    "新浪沪深涨幅榜 · 盘中约每 3 分钟扫描，最多 20 页。排除原观察池后每轮深查 32 只以内，轮换补采。行业 A/S 且盈亏比 ≥3 优先，其次按主力强度和盈亏比排序，展示前 5 只。点股票看依据，可加入自选。候选不代表买入触发。"}</p>`,action);
}
async function rescan81(){
  await post7({kind:"retry"});
  toast("已请求市场扫描和补采");
  await sync();
  update();
}
async function keep81(k) {
  await api("add/"+k,"POST");
  dlg.close();
  await sync();
  update();
  toast("已加入自选，后续扫描继续跟踪");
}

function stocks7(b) {
  let a = b.items.filter(
    (x) =>
      screen7 === "all" ||
      (screen7 === "auto" ? (b.discovery?.selected||[]).includes(x.code) :
      (screen7 === "pass"
        ? x.passed && verified7(x)
        : screen7 === "drop"
          ? !x.passed || !verified7(x)
          : x.imported)),
  );
  return (
    world82('stocks') +
    autoPicks81(b) +
    box7(
      "七项条件 · 全部观察股",
      `<div class="tiles70">${tile7("深度核对", b.items.length, "含观察池")}${tile7("初筛观察", b.passed, "含 R0 备选")}</div><div class="funnel70">${b.filters.map((f, i) => `<div>${esc(f)} <b>${b.items.filter((x) => verified7(x) && x.tests.slice(0, i + 1).every(Boolean)).length}</b></div>`).join("")}</div><p class="note">包含原观察池、自选及自动发现的候选。点击股票查看淘汰依据。资金源按个股切换，时间和口径见明细。R0 只作参考。</p>`,
      button7("＋ 自选", "add()"),
    ) +
    box7(
      '<span id="pool81">逐股明细</span>',
      tabs7(
        { all: "全部", auto: "池外", pass: "已通过", drop: "未通过", mine: "自定" },
        screen7,
        "filter7",
      ) + picks7(b, a),
    )
  );
}
function schedule7(b) {
  return box7(
    "执行时间表",
    `<div class="timeline70">${b.steps.map(([a, c, k]) => `<div class="${k === b.phase ? "now70" : ""}"><small>${hm(a)} – ${hm(c)}</small><b>${k}</b></div>`).join("")}</div><p class="note">09:30–09:45 观察，减仓优先。10:45 后才考虑首笔。13:45 后只接受回踩，14:30 起不新开仓。</p>`,
  );
}
function checklist7(b) {
  const a = b.breadth,
    vol = b.volume,
    w = b.answers,
    passed = b.items.filter((x) => x.passed && verified7(x)),
    n = b.items.length,
    missing = b.items.filter(
      (x) => x.tests.includes(null) || !x.confirmed,
    ).length,
    alt = b.items.filter((x) => x.flowSource === "新浪 R0 备选").length;
  const checks = [
    ["报告时间与基准日", b.stamp && b.prior],
    ["六问均有结论", w.length === 6 && w.every((x) => x != null)],
    ["竞价定档完成", b.locked && !b.missed],
    ["A50 折算与防线", b.anchor && b.line],
    [
      "三日均量及市场广度",
      vol.average && vol.ratio != null && a.day === vol.day,
    ],
    ["09:20 后的竞价记录", b.auction["09:25"]],
    ["核对外盘对应行业链", false],
    ["逐股复核前日资金强度", false],
    [
      "涨跌停与涨跌家数",
      [b.day, b.prior].includes(a.day) &&
        [a.up, a.down, a.rise, a.fall].every(Number.isFinite),
    ],
    ["完整七筛且使用主力口径", n && !missing && !alt],
    [
      "候选的止损、目标与盈亏比",
      passed.length && passed.every((x) => x.stop && x.goal && x.rr >= 3),
    ],
    ["持仓数据齐全且止损预算未超标", b.risk.ready && b.risk.used <= 2],
    ["分时执行窗口", b.steps.length === 14],
    [
      "已设防线和候选失效价",
      b.line && b.chosen.length && b.chosen.every((x) => x.stop > 0),
    ],
    ["列明缺口与来源", b.feeds && Object.keys(b.feeds).length],
  ];
  return box7(
    "手册自检 · " + checks.filter((x) => x[1]).length + " / 15",
    '<p class="note">逐股缺项或缓存 ' +
      missing +
      " 只，R0 备选 " +
      alt +
      " 只。外盘产业链和前日资金强度需人工复核。本表仅列证据，不能替代判断。</p>" +
      table(
        "检查项 当前证据",
        checks
          .map(([k, v], i) =>
            row(
              i + 1 + "　" + k,
              tag(
                v ? "具备" : i === 6 || i === 7 ? "人工核对" : "待核",
                v ? "ok70" : "hold70",
              ),
            ),
          )
          .join(""),
      ),
  );
}
function plan7(b) {
  return (
    world82('plan') +
    planHead7(b) +
    `<div class="toolbar">${button7("修改计划", "edit7()", "primary")}${button7("导入 Word / PDF", "import7()")}${button7("导出计划", "download7()")}${button7("立即校对", "act7({kind:'retry'})")}</div>
 ${box7(
   "本日计划标的",
   picks7(
     b,
     b.items.filter(
       (x) => x.imported || x.passed || b.chosen.some((y) => y.code === x.code),
     ),
   ) +
     '<p class="note">过筛仅进入观察。执行名单要求主线验证、盈亏比与日型同时满足，买点以实时触发为准。' +
     (b.missed ? "错过定档后不补开新仓。" : "") +
     "</p>",
   "执行 " + b.chosen.length + " 只",
 )}
 <div class="columns70">${questions7(b)}${schedule7(b)}</div>
 ${checklist7(b)}
 ${box7("仓位与最坏情形", `<p>总仓 ${fmt(b.risk.exposure)}%　·　止损预算 ${fmt(b.risk.used)} / 2%　·　${b.daytype === "观望日" ? "禁止加仓" : "上限 " + fmt(b.cap) + "%"}</p>` + table("代码 持仓 止损 目标 已过交易日", b.risk.positions.map((x) => row(x.code, fmt(x.weight) + "%", fmt(x.stop), fmt(x.goal), x.held)).join("")) + '<p class="note">单只 ≤12%，A级 ≤4%，行业 ≤25%。单笔风险 ≤1%。首次半仓，浮盈后才补。预算按止损成交估算，跳空与跌停可能带来更大损失。</p>', nav7("模拟账户", 5))}
 ${box7("版本记录", table("记录时刻 计划日 阶段 日型 防线 入围", b.versions.map((x) => row(x.stamp.slice(5, 16).replace("T", " "), x.day.slice(5), x.stage, x.kind, fmt(x.line), x.chosen.length)).join("")))}`
  );
}
function download7() {
  const raw = JSON.stringify(book7(), null, 2);
  if (phone) return phone.save(raw);
  const el = document.createElement("a");
  el.href = URL.createObjectURL(new Blob([raw], { type: "application/json" }));
  el.download = "观潮-" + book7().day + ".json";
  el.click();
  setTimeout(() => URL.revokeObjectURL(el.href), 2000);
}
async function post7(payload) {
  return api("handbook", "POST", { day: book7().day, ...payload });
}
async function act7(body) {
  await post7(body);
  await sync();
  update();
  toast(body.kind === "retry" ? "已请求重新校对" : "已更新");
}
function proof7() {
  const b = book7(),
    boards = Object.values(b.sectors).sort(
      (a, b) => (b.net || 0) - (a.net || 0),
    );
  if (!boards.length) return toast("等待行业行情返回");
  modal(
    "复核行业主线",
    `<p class="note">截至 ${b.prior}。公开行业净额不是主力净额。请用可追溯的连续主力排名核对，并填写公告、订单、政策或扩产证据。不能核实时保持待核。</p><label>行业<select id="sector7">${boards.map((s) => `<option value="${s.key}">${esc(s.name)} · 占比 ${fmt(s.share)}% · ${s.grade}</option>`).join("")}</select></label>
 <div class="form">${num("days7", "连续主力净流入且前五天数", 0)}${num("rank7", "末日主力排名", 0)}${num("limit7", "涨停家数", 0)}</div><label>来源、日期与产业依据<textarea id="proof7" maxlength="180"></textarea></label>
 <label><input type="checkbox" id="verify7"> 我已核对主力口径、连续性和产业逻辑</label><p><label><input type="checkbox" id="clear7"> 删除所选行业的复核记录</label></p>`,
    async () =>
      post7({
        kind: "proof",
        sector: $("sector7").value,
        sessions: +$("days7").value,
        rank: +$("rank7").value,
        limit: +$("limit7").value,
        source: $("proof7").value,
        verified: $("verify7").checked,
        clear: $("clear7").checked,
      }),
  );
}
function chartSet7() {
  const b = book7(),
    all = { ...b.world, ...b.sectors };
  for (let k of [
    "sh000001",
    "sz399001",
    "sz399006",
    "sh000688",
    ...b.items.map((x) => x.code),
  ])
    if (S.rows[k]) all[k] = S.rows[k];
  return all;
}
function pin7(k) {
  stars7.add(k);
  hides7.delete(k);
  saveCharts7();
}
function saveCharts7() {
  localStorage.setItem("hidden7", JSON.stringify([...hides7]));
  localStorage.setItem("star7", JSON.stringify([...stars7]));
  if (tab === 0) render7();
}
function hide7(k) {
  stars7.delete(k);
  hides7.add(k);
  saveCharts7();
}
function manage7() {
  const list = Object.entries(chartSet7());
  modal(
    "自定走势",
    `<p class="note">可置顶外盘、指数、板块或股票。在“选股”添加新股票后也可以在此选用。</p><div class="picker70">${list.map(([k, x]) => `<label><input type="checkbox" value="${k}" ${stars7.has(k) ? "checked" : ""}>${esc(x.name)}</label>`).join("")}</div>`,
    async () => {
      stars7 = new Set(
        [...dlg.querySelectorAll("input:checked")].map((n) => n.value),
      );
      for (let k of stars7) hides7.delete(k);
      saveCharts7();
    },
  );
}
function grids7(keys, b, all, rem = true) {
  return (
    '<div class="board70">' +
    keys
      .filter((k) => all[k] && !hides7.has(k))
      .map((k) => {
        const r = all[k],
          p = b.charts[k],
          arr = Object.values(p?.points || {}),
          s =
            arr.length > 1
              ? arr
              : r.path?.length
                ? r.path.map((n) => 100 * (n / r.path[0] - 1))
                : [];
        return `<article>${rem ? button7("×", "hide7('" + k + "')", "remove70") : ""}<b>${esc(r.name)}</b><div>${fmt(r.px)}　${pct(r.change)}</div>${line7(s)}<small>${arr.length > 1 ? "分时" : "历史 / 采样"}　${esc((r.stamp || b.sourceTime || "").slice(5, 16).replace("T", " "))}</small>${r.grade ? `<small>${r.grade} 级　净额 ${fmt(r.net)} 亿</small>` : ""}</article>`;
      })
      .join("") +
    "</div>"
  );
}
function monitor7(b) {
  let v = b.volume,
    a = b.breadth,
    all = chartSet7(),
    group = Object.keys(b.sectors)
      .filter((k) => !hides7.has(k))
      .sort((x, y) => (all[y][sort7] ?? -1e6) - (all[x][sort7] ?? -1e6));
  const ratio = v.ratio,
    delta = v.estimate && v.previous ? v.estimate - v.previous : null;
  const series = v.curve || [],
    title =
      ratio == null
        ? "等同口径数据"
        : ratio > 1.15
          ? "放量"
          : ratio < 0.65
            ? "低量 · 待核 20 日低点"
            : ratio < 0.85
              ? "缩量"
              : "平量";
  const keys = [
    ...new Set([
      ...stars7,
      "sh000001",
      "sz399001",
      "sz399006",
      "sh000688",
      ...Object.keys(b.world),
    ]),
  ];
  return (
    active7(b) +
    box7(
      "市场量能　" + title + (b.regime ? " · " + b.regime : ""),
      `<div class="tiles70">${tile7("沪深实际 / 亿", fmt(v.actual, 0), v.minute ? hm(v.minute) : "")}${tile7(v.minute === "1500" ? "收盘 / 亿" : "推算全天 / 亿", fmt(v.estimate, 0), delta == null ? "" : pct((100 * delta) / v.previous))}${tile7("三日均值 / 亿", fmt(v.average, 0), ratio ? fmt(ratio) + " 倍" : "")}</div>${line7(
        series.map((x) => x[1]),
        true,
      )}<div class="row"><small>09:30</small><small>相对昨日同分钟累计额 · %</small><small>${hm(v.minute)}</small></div><p class="note">昨日 ${fmt(v.previous, 0)} 亿 · 差额 ${fmt(delta, 0)} 亿。按昨日成交节奏估算，北交所未提供同口径分时成交额。</p>`,
      esc(v.day),
    ) +
    box7(
      "市场宽度",
      `<div class="tiles70">${tile7("上涨 / 下跌", (a.rise ?? "—") + " / " + (a.fall ?? "—"))}${tile7("涨停 / 跌停", (a.up ?? "—") + " / " + (a.down ?? "—"))}${tile7("涨跌家数差", a.day ? a.rise - a.fall : "—")}</div>`,
      esc(a.day),
    ) +
    box7(
      "自选走势与外盘",
      grids7(keys, b, all) +
        '<p class="note">全球市场仅供参考。分时线从本机首次收到数据起记录，历史线按日展示。行业与外盘更新可能延迟。</p>',
      button7("＋ 管理", "manage7()", "link"),
    ) +
    box7(
      "板块强度",
      tabs7(
        { net: "净流入", change: "涨幅", amount: "成交额" },
        sort7,
        "sortBoard7",
      ) +
        grids7(group.slice(0, 16), b, all) +
        '<p class="note">按新浪行业分类展示，行业净额仅作参考。核对连续主力和产业依据后再评 A / S 级。</p>',
      button7("复核", "proof7()", "link"),
    ) +
    box7(
      "竞价记录",
      table(
        "采样 价格 相对昨收 记录时间",
        Object.entries(b.auction)
          .map(([k, v]) => row(k, fmt(v.price), v.strength, v.time))
          .join(""),
      ) +
        '<p>竞价量比　${fmt(b.volumeRatio)} · 仅比较两个交易日有效定档快照</p><p class="note">09:15 只记录。09:20 后才核对，竞价与开盘不混用。</p>',
    )
  );
}
function sortBoard7(k) {
  sort7 = k;
  render7();
}
function log7() {
  const x = book7().journal;
  modal(
    "判断日志 · " + book7().prior,
    ["一个有数字的判断", "何时被证伪", "下一步动作", "信息来源与可核对数字"]
      .map(
        (q, i) =>
          `<label>${q}<textarea maxlength="280" id="note7${i}">${esc(x[["claim", "invalid", "next", "source"][i]])}</textarea></label>`,
      )
      .join("") +
      '<label>来源级别<select id="grade7">' +
      ["A 公告监管", "B 主流媒体", "C 研究预测", "D 未证实"]
        .map((v) => `<option ${v === x.grade ? "selected" : ""}>${v}</option>`)
        .join("") +
      "</select></label>",
    async () =>
      post7({
        kind: "log",
        claim: $("note70").value,
        invalid: $("note71").value,
        next: $("note72").value,
        source: $("note73").value,
        grade: $("grade7").value,
      }),
  );
}
function research7(b) {
  const x = b.journal;
  return (
    planHead7(b) +
    questions7(b) +
    box7(
      "计划复核",
      `<p>外盘按费半、纳指、道指顺序为 ${b.external.map((pct7) => pct(pct7)).join("　")}。费半主要观察设备与存储，纳指关注光通信与算力，道指侧重金融工业。联动是假设。</p><p>${b.passed} 只通过七筛。执行候选 ${b.chosen.map((y) => esc(y.name)).join("、") || "为空"}，${b.answers[3] ? "已录入主线证据" : "连续主力与产业催化仍需核对"}。计划外风险不会由外部模型覆盖。</p><div class="tabs70">${nav7("复核行业", 0)}${nav7("咨询模型", 15)}${nav7("看波段收益", 12)}</div>`,
    ) +
    box7(
      "判断日志 · " + b.prior,
      ["claim", "invalid", "next", "source", "grade"]
        .map(
          (k, i) =>
            `<p><b>${["判断", "证伪", "下一步", "来源", "可信度"][i]}</b>　${esc(x[k] || "待记录")}</p>`,
        )
        .join(""),
      button7("写三行", "log7()", "link"),
    ) +
    box7(
      "选股依据",
      picks7(
        b,
        b.items.filter((x) => x.passed && verified7(x)),
      ),
    )
  );
}
async function wave7(n = size7) {
  size7 = Number(n);
  const w = await api("wave");
  if (tab !== 12) return;
  let a = w.points.slice(-size7),
    start = a[0]?.nav,
    returns = a.map((x) => 100 * (x.nav / start - 1)),
    last = a.at(-1),
    peak = start,
    draw = 0;
  for (const x of a) {
    peak = Math.max(x.nav, peak);
    draw = Math.min(draw, 100 * (x.nav / peak - 1));
  }
  page.innerHTML =
    box7(
      "按计划执行 · 模拟波段",
      tabs7(
        { 5: "5 日", 10: "10 日", 20: "20 日", 60: "60 日" },
        String(size7),
        "wave7",
      ) +
        `<div class="tiles70">${tile7("波段收益", w.fills && a.length > 1 ? pct(returns.at(-1)) : "—")}${tile7("最大回撤", w.fills && a.length > 1 ? pct(draw) : "—")}${tile7("计划成交", w.fills + " 笔", "累计")}</div>
 ${w.fills && a.length > 1 ? line7(returns, true) : '<p class="empty">尚无完整的计划成交波段。启用当日条件模拟并记录至少两日净值后展示曲线。</p>'}
 <p class="note">仅核算手册条件下的模拟成交，按 100 万初始资金扣除费用，区间以首个有效估值为基准。现金不动为 0%。已记录 ${a.length} 个估值点，未纳入 ${w.excluded} 笔。历史行情不能还原缺失的盘中条件。</p>` +
        table(
          "交易日 模拟净值 累计收益 上证",
          a
            .slice()
            .reverse()
            .map((x) => row(x.day, fmt(x.nav), pct(x.net), fmt(x.index)))
            .join(""),
        ),
      nav7("模拟账户", 5),
    ) +
    box7(
      "条件情景 · 不预测收益",
      table(
        "股票 参考价 到止损 到目标 盈亏比",
        book7()
          .items.filter((x) => x.passed || x.imported)
          .map((x) =>
            row(
              esc(x.name),
              fmt(x.entry),
              x.stop ? pct(100 * (x.stop / x.entry - 1)) : "—",
              x.goal ? pct(100 * (x.goal / x.entry - 1)) : "—",
              fmt(x.rr),
            ),
          )
          .join(""),
      ) +
        '<p class="note">按单股参考价计算，未扣成本。目标在参考价以下时没有正向空间。</p>',
      button7("独立均线研究", "go(13)", "link"),
    );
}
function render7() {
  const b = book7();
  if (!b) {
    page.innerHTML = paired9() ? nasPanel9() : '<div class="card">正在准备交易日历与行情…</div>';
    return;
  }
  page.innerHTML =
    '<div class="book70">' +
    strategyView(() => ({ 0: monitor7, 1: stocks7, 2: plan7, 6: research7, 10: front7 }[tab](b))) +
    "</div>";
}

let venue82 = "CN";
const currency82 = {CN:"元",HK:"港元",US:"美元"};
const phases82 = {watch:"等待突破",triggered:"突破已提醒",invalid:"条件失效",target:"止盈已提醒",stop:"止损已提醒"};
const clock82 = s => s?.slice(5,19).replace("T"," ") || "—";
const fresh82 = p => !S.nas?.stale && p.seen && Math.abs((Date.parse(S.alertNow)||Date.now())-Date.parse(p.seen))<=30000;
function select82(m){ venue82=m; update(); }
async function refresh82(){
  const ok=await api("scan/"+venue82,"POST");
  toast(paired9()?"已请求同步 NAS":ok?"已启动全量扫描":"正在扫描或距上次请求不足 30 秒");
  await sync(); update();
}
function details82(i,ended=false){
  const m=venue82,r=S.universe.markets[m],p=(ended?r.ended:r.plans)[i];
  if(!p)return;
  const active=!ended && S.opened[m] && fresh82(p);
  const endReason=p.phase==="invalid"
    ? (p.last<=p.stop?"突破前先触及止损线":"突破前已到达或越过目标价")+"，未触发买入观察"
    : phases82[p.phase];
  const quote=ended
    ? (p.seen && p.last ? endReason+" · 结束时报价 "+esc(p.last) : "未保留结束时的报价")
    : (active ? "近期报价 "+esc(p.last) : "当前没有交易时段内的有效新报价");
  const source=(active||ended) && p.seen && p.last
    ? " · "+esc(p.provider||"来源未记录")+" "+esc(clock82(p.seen))+" 市场当地时间" : "";
  dlg.innerHTML=`<div class="row" data-live-plan="${esc(p.code)}" data-session="${p.day}"><h2>${esc(p.name)}　${esc(p.code)}</h2>${button7("关闭","dlg.close()")}</div>
  <p>${markets[m]} · ${p.day} · ${phases82[p.phase]} · ${currency82[m]}</p>
  <div class="tiles70 levels82">${tile7("突破",p.entry)}${tile7("止损",p.stop)}${tile7("止盈",p.target)}</div>
  <h3>入选依据 · ${p.score} 分</h3>
  <p>涨幅 ${pct(p.change)}　成交 ${p.amount} 亿${currency82[m]}　日内位置 ${p.strength}%</p>
  <p>当时价格 ${p.px}　最高 ${p.hi}　最低 ${p.lo}</p>
  <p class="note">入选快照 · ${clock82(p.stamp)} 市场当地时间<br>生成于 ${clock82(p.created)} 北京时间</p>
  <h3>触发规则</h3>
  <p>观察价为入选时日高上方 0.1%。首次达到突破价且未到目标时提醒买入观察。随后触及止损或止盈价时提醒卖出观察。突破前先触及止损或直接越过目标则失效。</p>
  <p>止损距离取日内价差的一半，限制在突破价的 1.5%–4%。目标距离为止损距离的两倍，阈值仅供观察。</p>
  <p class="note">${quote}${source}。仅使用 30 秒内且无冲突的常规交易时段报价。各阶段仅提醒一次。未接入真实成交，卖出提醒按模拟突破记录判断，须自行核对持仓及可卖数量。</p>
  ${button7("查看信号记录","dlg.close();go(4)","link")}`;
  if(!dlg.open)dlg.showModal();
}
function refreshDetails82(){
  const {livePlan,session}=dlg.querySelector("[data-live-plan]").dataset;
  const r=S.universe.markets[venue82];
  const top=dlg.scrollTop;
  const index = a => a?.findIndex(p=>p.code===livePlan && p.day===session) ?? -1;
  if(index(r.plans)>=0)details82(index(r.plans));
  else if(index(r.ended)>=0)details82(index(r.ended),true);
  else {dlg.close();toast("该计划已结束，交易日或收盘快照已更新");}
  dlg.scrollTop=top;
}
const rejection82 = {
  unclosed:"未确认收盘",
  date:"非基准日", idle:"无有效成交量或成交额", stale:"超过 20 分钟",
  ahead:"时间超前", conflict:"跨源冲突"
};
function exclusions82(){
  const r=S.universe.markets[venue82];
  dlg.innerHTML=`<div class="row"><h2>${markets[venue82]} · 未计入有效成交</h2>${button7("关闭","dlg.close()")}</div>
    <p class="note">${clock82(r.at)} 北京时间 · 基准日 ${esc(r.basis)}。每只只计一个原因，每类最多列出 5 个示例。缺报另计。</p>
    ${Object.entries(r.rejected).map(([k,n])=>`<h3>${esc(rejection82[k]||k)} · ${n} 只</h3>
      <p class="note">${esc(r.rejectedCodes?.[k]?.join("　"))}</p>`).join("")}
    <p class="note">盘中初筛剔除超过 20 分钟的报价。买卖观察仅使用 30 秒内的有效新报价。</p>`;
  dlg.showModal();
}
function world82(mode){
  const u=S.universe;
  if(!u)return "";
  const m=venue82, r=u.markets[m], busy=u.progress[m],home=mode==="home";
  const tabs=Object.keys(markets).map(k=>{
    const d=u.markets[k],p=u.progress[k];
    return `<button class="${k===m?"here82":""}" onclick="select82('${k}')">
      <b>${markets[k]}</b><small>${S.opened[k]?"盘中":"休市"}</small>
      <strong>${p?(p.total?p.read+" / "+p.total:"读取目录"):d?d.read+" / "+d.total:"等待扫描"}</strong>
      <small>${u.errors[k]?"等待重试":p?"扫描中":d?d.plans.length+" 监测 · 缺 "+d.missing:"自动启动"}</small></button>`
  }).join("");
  let body=`<div class="markets82">${tabs}</div>`;
  if(u.closingWait?.[m])body+=`<p class="note">正在等待收盘报价。北京时间 ${esc(clock82(u.closingWait[m]))} 后复核下一交易日计划。</p>`;
  else if(r?.closingPending)body+='<p class="banner warn">多数收盘报价尚未确认，暂不锁定新计划。系统将自动复查。</p>';
  if(u.errors[m])body+=`<p class="banner warn">${esc(u.errors[m])}</p>`;
  if(busy)body+=`<progress max="${busy.total||1}" value="${busy.read}"></progress><p class="note">${busy.total?"正在分批核对报价":"正在获取市场目录"}${r?"，下方为上一轮":"，首次加载可能需要几分钟"}</p>`;
  if(r){
    const origin={CN:"新浪沪深京 A 股",HK:"港交所 Equity",US:"Nasdaq Trader 全美挂牌股目录"}[m];
    const action=home?nav7("全部计划",2):button7(phone?(phone.active()?"停止后台":"后台监测"):"通知权限","notify()","link");
    body+=`<div class="auto-meta81"><span>${origin} · 腾讯报价${r.secondary?" / 新浪补采 "+r.secondary:""} · ${clock82(r.at)} 北京</span>${action}</div>`;
    if(r.cached||r.missing){
      const settled=r.valid>0 && r.gapRounds>=3;
      const pace=settled ? "连续多轮缺口相同，已恢复常规扫描。" : "约 90 秒后重试。";
      body+=`<p class="banner warn">${r.cached?"使用 "+esc(r.directory)+" 缓存名单。":""}${r.missing?"仍缺 "+r.missing+" 只 · "+esc(r.missingCodes.slice(0,6).join(" "))+"。":""}${!busy&&!u.errors[m]?pace:""}</p>`;
    }
    if(!home){
      body+=`<div class="tiles70 stats81">${tile7("应扫",r.total,"按代码去重")}${tile7("已读",r.read,"重试 "+r.retry+" 只")}${tile7("有效成交",r.valid,"未计入 "+(r.read-r.valid)+" 只")}${tile7("符合初筛",r.count,r.basis)}</div>`;
      const reasons=Object.entries(r.rejected||{}).map(([k,n])=>`<span>${esc(rejection82[k]||k)} ${n}</span>`);
      if(reasons.length)body+=`<div class="exclusions82"><div>${reasons.join("")}</div>${button7("查看示例","exclusions82()","link")}</div>`;
    }
    const watching = r.plans.filter(p=>p.phase==="watch").length;
    const ended = r.ended||[];
    body+=`<div class="flow84"><span>待突破 <b>${watching}</b></span><span>跟踪退出 <b>${r.plans.length-watching}</b></span><span>候补 <b>${r.waiting||0}</b></span><span>已结束 <b>${ended.length}</b></span></div>`;
    if(r.repair)body+=`<p class="note">待核验 ${r.repair} 只 · 已补回 ${r.recovered||0} 只${r.deferred?" · 待重试 "+r.deferred+" 只":""}</p>`;
    if(r.refillChecked||r.refillPending)body+=`<p class="note">补位复查 ${r.refillChecked||0} 只 · ${r.refillPending||0} 只报价过早或不可用，未参与本轮补位。盘中只用空位出现时或之后、30 秒内的有效报价。</p>`;
    const cards=r.plans.map((p,i)=>({p,i})).sort((a,b)=>Number(b.p.phase==="triggered")-Number(a.p.phase==="triggered")).slice(0,home?2:5).map(({p,i})=>`
      <button class="plan82" onclick="details82(${i})">
        <span><b>${esc(p.name)}</b><small>${esc(p.code)} · ${p.score} 分</small></span>
        <span class="break82">${p.entry}<small>突破</small></span>
        <span>${p.stop}<small>止损</small></span>
        <span>${p.target}<small>止盈</small></span>
        <span class="phase82">${phases82[p.phase]} ›<small>${!["watch","triggered"].includes(p.phase)?"已结束":!S.opened[m]?"休市":fresh82(p)?"现价 "+p.last:"等新报价"}</small></span>
      </button>`).join("");
    body+=`<div class="row heading82"><b>${r.day}　突破观察计划</b><small>${currency82[m]} · 当地交易日</small></div>
     <div class="plans82">${cards||'<p class="note">暂无符合条件的计划，等待下一轮扫描。</p>'}</div>`;
    if(ended.length)body+=`<h3>最近结束 · 当日不再入选</h3><div class="ended84">${ended.slice(home?-2:-5).reverse().map((p,i)=>`<button class="link" onclick="details82(${ended.length-1-i},true)">${esc(p.name)} · ${phases82[p.phase]} · ${clock82(p.seen).slice(-8)}</button>`).join("")}</div>`;
    if(!home&&r.nextUp?.length)body+=`<p class="note">候补前列 · ${r.nextUp.map(x=>esc(x.name)+" "+x.score).join("　")}<br>空位出现后重新扫描，按最新排名补位。</p>`;
    if(!home)body+=`<p class="note">每市同时最多监测 5 份，原计划价位固定。失效、止盈或止损后自动补位，收盘后核对收盘快照生成次日计划。点计划查看入选依据。盘中仅用 30 秒内报价提醒，延迟行情可能无法触发。${phone?"请开启后台监测并允许通知。":"请保持页面打开并允许通知。"}</p>`;
    if(mode==="stocks")body+=`<h3>本轮强势榜</h3><p class="note">盘中约每 5 分钟重扫。涨幅 1% 至不足 9%，股价至少 1，日内位置 ≥65%，成交额至少 ${{CN:"1 亿元",HK:"3,000 万港元",US:"5,000 万美元"}[m]}。按日内位置、涨幅和成交额综合打分。榜单变化不改已生成的触发价。</p>${table("标的 涨幅 日内位置 得分",r.leaders.map(x=>row(esc(x.name)+"<br><small>"+esc(x.code)+"</small>",pct(x.change),x.strength+"%",x.score)).join(""))}`;
  }
  return box7(mode==="plan"?"三地自动计划":"全市场选股",`<div class="world82">${body}<p class="note">独立模拟观察，不修改 A 股竞价定档或自动下单。</p></div>`,
      home?nav7("查看选股",1):busy?tag("扫描中","blue"):button7(paired9()?"同步 NAS":"重扫 "+markets[m],"refresh82()","primary"));
}
