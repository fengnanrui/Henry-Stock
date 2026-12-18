// Shared by the local application and the self-contained demonstration.
let reportData;
const miss = '<span class="muted">数据缺失</span>';
function value(v, d = 2) {
  return v == null
    ? miss
    : typeof v === "number"
      ? fmt(v, Number.isInteger(v) ? 0 : d)
      : esc(v);
}
function detail(title, body) {
  dlg.innerHTML = `<div class="row"><h2>${esc(title)}</h2><button onclick="dlg.close()">关闭</button></div>${body}`;
  if (!dlg.open) dlg.showModal();
}
function inspect(content, title = "原始记录") {
  detail(title, "<pre>" + esc(JSON.stringify(content, null, 2)) + "</pre>");
}
function trace(i) {
  const r = reportData;
  const t = r.links[i];
  inspect(
    {
      ...t,
      method:
        "先用目的市场交易日之前最后一根外盘日线配对，再对最多 60 组收益估算 β。样本内方向命中率不能外推。",
      source: r.world[t.src],
      columns: ["来源日期", "目标日期", "外盘涨跌%", "A 股涨跌%"],
      cache: r.cached,
    },
    "联动证据 · " + t.fromName + " → " + t.toName,
  );
}
function planCard(r) {
  const p = r.p,
    held = r.portfolio.filter((x) => x.base);
  return `<div class="printcard"><div class="row"><h2>${r.day}　执行卡</h2>${tag(r.demo ? "演示数据" : "研究记录", "blue")}</div>
 <p>上证 ${p.line} · 09:45–10:15 首次连续 15 分钟站上或跌破确认。未确认不行动，09:45 前不成交。</p>
 <p><b>破位　43% → 34% 下限</b>　10:15–10:45 分 2–3 笔。 ${held
   .filter((x) => x.low !== x.base)
   .map((x) => x.name + " " + x.base + "→" + x.low + "%")
   .join("，")}</p>
 <p><b>守住　43% → 48% 上限</b>　设备翻红，两市累计 ≥ ${p.amount} 亿，创业板 ≥ ${p.growth}，科创 50 ≥ ${p.star}，跌停 ≤ ${p.limit} 家，午后还需半日 ≥ ${p.noon} 亿。</p>
 <p>10:45–11:30 北方华创 ${p.bf.join("–")}，首笔 1.5%。13:00–13:45 首笔确认并恢复至 ${p.recovery} 后补至 3%。13:45–14:30 雅克科技 ${p.yak.join("–")}，上限 2%。</p>
 <p>14:30 停止新开仓，14:50 只记录。单只 ≤ 12%。缺少条件暂停，不能超预算凑手数。</p>
 ${table("股票 基准/中值 止损 目标 盈亏比", r.portfolio.map((x) => row(x.name, fmt(x.mid), fmt(x.stop), fmt(x.goal), value(x.rr))).join(""))}
 <p class="note">生成于 ${esc(r.stamp)} · 条件情景未计费 · 研究记录，不构成投资建议。</p></div>`;
}
function printCard() {
  const div = document.createElement("div");
  div.id = "paper-print";
  div.innerHTML = planCard(reportData);
  document.body.append(div);
  if (window.Handset) {
    window.Handset.printPage();
    setTimeout(() => div.remove(), 60000);
  } else {
    window.print();
    div.remove();
  }
}
function renderResearch(r) {
  reportData = r;
  const p = r.p,
    a = r.tech,
    sh = a.sh000001,
    prior = r.prior;
  const world = (keys) =>
    keys.map((k) => {
      const x = r.world[k];
      return [
        x?.name || k,
        x?.phase,
        x?.px,
        x?.change,
        x?.stamp?.slice(0, 19).replace("T", " "),
        x?.beijing?.slice(5, 19).replace("T", " "),
        x?.source,
      ];
    });
  const fields = [
    ["up", "涨停家数"],
    ["down", "跌停家数"],
    ["seal", "封板率 %"],
    ["height", "连板高度"],
    ["rise", "上涨家数"],
    ["fall", "下跌家数"],
    ["amount", "成交额 亿"],
  ];
  const [m0, m] = r.mood,
    buys = r.portfolio.filter((x) => x.zone),
    held = r.portfolio.filter((x) => x.base);
  const section = (id, title, html) =>
    `<section class="card report-section" id="part${id}"><h2><em>0${id}</em>${title}</h2>${html}</section>`;
  const tb = (i, title, heads, rows, more = "") =>
    `<article data-table="${i}"><div class="row"><h3>${title}</h3><small>表 ${String(i).padStart(2, "0")}</small></div>${table(heads, rows.map((cells, j) => row(...cells.map((x) => value(x)), ...(more ? [more(j)] : []))).join("") || row(miss))}</article>`;
  const morning = [
    ["09:15–09:25", "集合竞价", "仅记录，不交易"],
    ["09:25–09:30", "预判", "不覆盖连续确认"],
    ["09:30–09:45", "硬锁", "所有模拟成交暂停"],
    ["09:45–10:15", "确认", "连续 15 分钟同侧"],
    ["10:15–10:45", "破位", "30 分钟内分批核对"],
    ["10:45–11:30", "守住", "北方华创 1.5%"],
    ["11:30–13:00", "午休", "半日 ≥ " + p.noon + " 亿"],
  ];
  const afternoon = [
    ["13:00–13:45", "补仓", "确认首笔，上证 ≥ " + p.recovery],
    ["13:45–14:30", "条件单", "雅克科技 2%"],
    ["14:30–14:50", "定仓", "不新增"],
    ["14:50–15:00", "收盘记录", "不下单"],
    ["15:05", "对账", "核对计划与模拟流水"],
  ];
  const worst = Math.min(...r.scenarios.map((x) => x[2])),
    best = Math.max(...r.scenarios.map((x) => x[2]));
  const src = Object.keys(r.cached || {}).length;
  let performance = r.contrib > sh.change ? "跑赢" : "未跑赢";
  let clash =
    m.up == null || m.down == null
      ? "涨跌停数据不足，无法判断情绪分化。"
      : (m.up - m.down) * sh.change < 0
        ? "指数与涨跌停差方向相反，留意分化。"
        : "指数与涨跌停差未出现方向冲突。";
  const n = r.picks.filter((x) => x.at(-1) === "通过").length;
  const usd = r.world.usNVDA;
  return `<div class="brief" id="report" onclick="reportClick(event)">
 <section class="mast"><div class="row"><div class="kicker">${r.demo ? "演示数据" : "盘前研究"}　 /　${esc(r.day)}　 /　${esc(r.stage)}</div><small>${esc(r.stamp.slice(0, 19).replace("T", " "))} 北京</small></div>
 <div class="lead">上证 <strong>${fmt(p.line)}</strong> 是今日分支线</div>
 <p>前收 ${fmt(sh.px)}，相对分支线 ${fmt(sh.px - p.line)} 点。先确认方向，再核对个股和量能。${clash}</p>
 <div class="paths"><div><b>守住　43% → 48%</b><span>${r.n ? fmt(r.prob, 1) + "%" : "样本不足"}</span><p>满足全部条件后分时核对两只候选股</p></div><div><b>破位　43% → 34%</b><span>${r.n ? fmt(100 - r.prob, 1) + "%" : "样本不足"}</span><p>10:15 起分批减仓，保留 34% 参考底仓</p></div></div>
 <div class="row summary"><span>最差情景　${pct(worst)}</span><span>中性　${pct(r.scenarios[1][2])}</span><span>最好情景　${pct(best)}</span><button class="link" onclick="showSources()">查看计算依据 ↗</button></div>
 <small>概率采用近 ${r.n} 日收盘高于前一日 MA20 的样本频率，未验证盘中预测能力。情景仅作压力测试，实际损失可能更大。</small></section>
 <div class="jump">${["隔夜", "亚太", "关键位", "复盘", "情绪", "联动", "选股", "调仓", "执行卡"].map((v, i) => `<button onclick="$('part${i + 1}').scrollIntoView({behavior:'smooth'})">${v}</button>`).join("")}</div>
 <div class="banner">根据 ${r.prev} 收盘、外盘快照和模型权重生成。参考持仓 ${held.map((x) => x.name + x.base + "%").join("、")}。当前模拟账户另计。行情可能延迟，点击表格数据查看依据。自选池净流入覆盖 ${r.picks.filter((x) => x[7] != null).length} / ${r.picks.length}，缺项不参与筛选。</div>
 ${section(
   1,
   "隔夜市场",
   tb(
     1,
     "美国市场",
     "品种 时段 现价 涨跌% 当地时间 北京时间 来源",
     world([
       "us.DJI",
       "us.INX",
       "us.IXIC",
       "gb_sox",
       "usNVDA",
       "usSNDK",
       "usMU",
       "usTSM",
     ]),
   ) +
     tb(
       2,
       "美东时段隔离 · 英伟达",
       "时段 窗口 价格 状态",
       [
         ["盘前", "04:00–09:30"],
         ["常规", "09:30–16:00"],
         ["盘后", "16:00–20:00"],
         ["夜盘", "需授权"],
       ].map(([k, t]) => [
         k,
         t,
         usd?.phase === k || (k === "常规" && usd?.phase === "收盘")
           ? usd.px
           : null,
         usd?.phase === k ? usd.stamp : "无独立快照",
       ]),
     ) +
     tb(
       3,
       "衍生品与宏观",
       "品种 时段 最新 涨跌% 当地时间 北京时间 来源",
       world([
         "hf_CHA50CFD",
         "hf_HSI",
         "^TNX",
         "DX-Y.NYB",
         "fx_susdcnh",
         "fx_susdjpy",
         "fx_susdkrw",
         "hf_GC",
         "hf_SI",
         "hf_HG",
         "hf_CL",
       ]),
     ),
 )}
 ${section(2, "亚太早盘", `<p>A50 相对前结算等比映射上证　<b>${value(r.implied)}</b>。仅为比例情景，不能替代竞价。日期早于计划日的亚洲数据是前收参考。</p>` + tb(4, "日韩台与香港", "品种 时段 最新 涨跌% 当地时间 北京时间 来源", world(["^N225", "^KS11", "^KQ11", "^TWII", "hkHSI", "000660.KS", "005930.KS", "8035.T", "6857.T", "6146.T", "6920.T", "2330.TW"])))}
 ${section(
   3,
   "指数关键位",
   tb(
     5,
     "前收与均线",
     "指数 收盘 MA5 MA10 MA20 MA60 距MA20%",
     ["sh000001", "sz399006", "sh000688", "sh000300"].map((k) => {
       let x = a[k];
       return [
         x?.name || k,
         x?.px,
         x?.m5,
         x?.m10,
         x?.m20,
         x?.m60,
         x?.m20 ? 100 * (x.px / x.m20 - 1) : null,
       ];
     }),
   ),
 )}
 ${section(
   4,
   "前日复盘",
   `<p>模型组合 ${pct(r.contrib)}，${performance}上证。相对上证 ${value(r.bench.sh000001)} 个百分点，相对沪深 300 为 ${value(r.bench.sh000300)} 个百分点。</p>` +
     tb(
       6,
       "参考组合归因",
       "标的 权重% 涨跌% 主力净流入亿 贡献pp",
       held.map((x) => [
         x.name,
         x.base,
         a[x.code].change,
         a[x.code].flow,
         x.contribution,
       ]),
     ) +
     `<p>做对　${esc(prior?.good || "尚无当日可核实的模拟记录")}</p><p>改进　${esc(prior?.error || "暂无证据，不推断操作错误")}</p>`,
 )}
 ${section(
   5,
   "A 股结构",
   tb(
     7,
     "市场情绪与成交",
     "项目 " + r.mood[0].day + " " + r.prev + " 变化",
     fields.map(([k, n]) => [
       n,
       m0[k],
       m[k],
       m[k] != null && m0[k] != null ? m[k] - m0[k] : null,
     ]),
   ) +
     tb(8, "行业与资金", "行业 涨跌% 主力净流入亿 截止", r.sectors) +
     `<p>① ${clash}</p><p>② ${m.amount == null ? "缺少前日成交。" : m.amount >= p.amount ? "前日成交达到门槛，今天仍按实际累计核验。" : "前日量能不足，今天等待确认。"}</p><p>③ ${n} 只通过全部筛选，缺少资金字段的标的无法通过。</p>`,
 )}
 ${section(
   6,
   "全球联动",
   `<p class="note">按先后收盘配对，理论幅度 = 当前来源涨幅 × 历史 β。命中率为同一窗口内方向一致比例，不能当作样本外胜率。少于 20 对不估算。使用 ${src} 组同日历史缓存。</p>` +
     tb(
       9,
       "滚动 60 对日收益",
       "外盘 A股 样本 相关 β 外盘% 理论% 命中率% 证据",
       r.links.map((x) => [
         x.fromName,
         x.toName,
         x.n,
         x.corr,
         x.beta,
         x.move,
         x.effect,
         x.hit,
       ]),
       (i) => `<button class="mini" onclick="trace(${i})">样本</button>`,
     ),
 )}
 ${section(
   7,
   "选股与排除",
   tb(
     10,
     "自选池 · 量价筛选",
     "代码 名称 前收 PE RSI6 距MA20% 换手% 净流入亿 结论",
     r.picks.filter((x) => x.at(-1) === "通过"),
   ) +
     tb(
       11,
       "条件跟踪 · 模型名单",
       "标的 角色 入场区间 前提 止损 目标 盈亏比 风险",
       buys.map((x, i) => [
         x.name,
         i ? "辅助" : "首选",
         x.zone.join("–"),
         "守住 + 板块 + 量能 + 风控",
         x.stop,
         x.goal,
         x.rr,
         i ? "量能不足" : "预算与价格上限",
       ]),
     ) +
     tb(
       12,
       "未通过完整筛选",
       "标的 原因",
       r.picks.filter((x) => x.at(-1) !== "通过").map((x) => [x[1], x.at(-1)]),
     ) +
     '<p class="note">模型名单来自原交易计划。筛选与条件跟踪独立，筛选结果不自动替换模型。</p>',
 )}
 ${section(
   8,
   "交易计划",
   tb(
     13,
     "分支调仓 · 只执行其一",
     "标的 原权重% 破位% 守住上限%",
     r.portfolio.map((x) => [x.name, x.base, x.low, x.high]),
   ) +
     tb(14, "上午盯盘", "时间 动作 条件", morning) +
     tb(15, "下午盯盘", "时间 动作 条件", afternoon) +
     tb(
       16,
       "买入参数",
       "标的 仓位% 下沿 上沿 中值 止损 目标 盈亏比",
       buys.map((x) => [
         x.name,
         x.high,
         ...x.zone,
         x.mid,
         x.stop,
         x.goal,
         x.rr,
       ]),
     ) +
     tb(
       17,
       "全组合风控",
       "标的 基准/中值 止损 目标 盈亏比",
       r.portfolio.map((x) => [x.name, x.mid, x.stop, x.goal, x.rr]),
     ) +
     tb(
       18,
       "三情景与额外压力测试 · 不含费用",
       "情景 仓位% 资产影响%",
       r.scenarios,
     ) +
     tb(19, "五项观察", "指标 门槛 对应动作", [
       ["上证", p.line, "连续确认分支"],
       ["创业板", p.growth, "跌破暂停新增"],
       ["科创 50", p.star, "跌破复核减半"],
       ["跌停家数", p.limit, "超限停止新增"],
       ["两市成交亿", p.amount, "不足不新增"],
     ]),
 )}
 ${section(9, "纪律与执行卡", tb(20, "纪律来源", "日期 事件 纪律", r.config.discipline) + tb(21, "本周日历", "日期 类型 事项 来源", r.calendar) + planCard(r))}
 </div>`;
}
function showSources() {
  let r = reportData;
  inspect({
    生成: r.stamp,
    数据采集: r.source,
    前收日: r.prev,
    规则: r.config,
    上证收盘序列: r.series.sh000001,
    算法: "分支历史频率为收盘高于前一日 MA20 的天数占比。盈亏比为目标减中值除以中值减止损，情景为各权重乘价格变动之和。",
    来源: r.demo
      ? "演示数据"
      : "腾讯证券日线与快照、东方财富资金与涨跌停、Yahoo 与新浪外盘，均为 B 级非官方快照。",
    历史缓存: r.cached,
    日线来源: r.barSources,
  });
}
function reportClick(e) {
  const cell = e.target.closest("td");
  if (!cell || e.target.closest("button")) return;
  const r = reportData,
    i = Number(cell.closest("article")?.dataset.table);
  let key = cell.parentElement.cells[0].innerText;
  const pair = Object.entries({ ...r.tech, ...r.world }).find(
    ([k, v]) => k === key || v.name === key,
  );
  const obj =
    i === 7
      ? r.mood
      : i === 8
        ? r.sectors
        : pair
          ? {
              行情: r.world[pair[0]],
              指标: r.tech[pair[0]],
              日线: r.series[pair[0]],
            }
          : r.p;
  inspect({
    项目: key,
    表号: i || "执行卡",
    生成时间: r.stamp,
    输入采集: r.source,
    行: cell.parentElement.innerText,
    证据: obj,
    日线来源: r.barSources,
    参数: r.p,
    模型: r.config.version,
    来源: r.demo
      ? "演示数据"
      : "腾讯行情、东财资金与涨跌停池、Yahoo、新浪，非交易所直连",
  });
}
