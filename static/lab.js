let day, run;
const lab = $("desk");
$("session").innerHTML = DATA.map(
  (d, i) => `<option value="${i}">${d.report.day} · ${i + 1}/20</option>`,
).join("");
$("back").hidden = location.protocol === "file:";
function selectDay() {
  day = DATA[+$("session").value];
  reportData = day.report;
  showLab();
}
function showLab() {
  clearInterval(run);
  lab.innerHTML = `<p class="banner warn">演示数据 · 20 个交易日连续模拟，使用同一计划计算与撮合函数，未连接网络。每个交易日 242 个时点。研究记录，不构成投资建议。</p>
 <div class="slider card flex"><b id="when"></b><button onclick="autoStep()">播放 / 暂停</button><input id="slider" type="range" min="0" max="241" value="75" oninput="step()"><button onclick="$('slider').value=241;step()">收盘</button></div><div id="frame"></div>`;
  step();
}
function autoStep() {
  if (run) {
    clearInterval(run);
    run = 0;
    return;
  }
  if (+$("slider").value === 241) $("slider").value = 0;
  run = setInterval(() => {
    if (+$("slider").value >= 241) {
      clearInterval(run);
      run = 0;
      return;
    }
    $("slider").value = +$("slider").value + 1;
    step();
  }, 180);
}
function step() {
  let j = +$("slider").value,
    [t, q, b, w] = day.frames[j],
    points = day.frames.slice(0, j + 1).map((x) => x[1].sh000001),
    line = day.report.p.line;
  $("when").textContent = hm(t);
  const paths = points
    .map((x, i) => i * 4 + "," + (80 - 4 * (x - line)))
    .join(" ");
  $("frame").innerHTML =
    `<div class="grid"><div class="card"><div class="row"><h2>上证 ${fmt(q.sh000001)}</h2>${tag(b, "blue")}</div><p>分支线 ${line} · 设备 ${pct(q.sector)} · 两市 ${q.amount} 亿 · 跌停 ${q.down} 家</p><svg viewBox="0 0 970 160"><path d="M0 80H970" stroke="#db9a42" stroke-dasharray="6 6"/><polyline points="${paths}" stroke="#3564ef" stroke-width="3" fill="none"/></svg><p class="note">09:30 至 15:00 · 拖动时间轴逐步核对</p></div><div class="card"><h2>执行条件</h2>${day.report.config.windows.map(([a, e, n], i) => `<div class="row rule">${hm(a)} ${n} ${tag(w[i])}</div>`).join("")}</div></div>
 <section class="card"><h2>触发证据</h2>${
   day.log
     .filter((x) => x.t <= t)
     .map(
       (x, i) =>
         `<div class="log">${hm(x.t)}　${esc(x.msg)} <button class="link" onclick="inspect(day.log[${i}])">查看理由</button></div>`,
     )
     .join("") || "等待信号"
 }
 ${table(
   "成交时间 股票 数量 成交价 费用 规则",
   day.review.fills
     .filter((f) => f.stamp.slice(11, 16) <= hm(t))
     .map((f) => row(f.stamp.slice(11, 16), f.code, f.qty, f.px, f.fee, f.rule))
     .join(""),
 )}</section>`;
}
function showReport() {
  clearInterval(run);
  run = 0;
  lab.innerHTML = renderResearch(day.report);
}
function showPnL() {
  clearInterval(run);
  run = 0;
  const r = day.review,
    s = day.stats;
  lab.innerHTML = `<section class="card"><h2>${r.day}　收盘模拟净资产 ${fmt(r.nav)}</h2><p>当日 ${pct(r.ret)}　最大回撤 ${pct(s.drawdown)}　胜率 ${pct(s.win)}　盈亏比 ${value(s.ratio)}</p>
 <p>${r.good}</p><p>${r.error}</p>${table("标的 行业 持有 择时 贡献", r.attr.map((x) => row(...x)).join(""))}
 ${table("参考情景 计划% 偏差pp", r.scenarios.map((x) => row(...x)).join(""))}
 ${table("交易日 净资产", s.curve.map((x) => row(...x)).join(""))}<button onclick="inspect(day.review)">完整账本与证据</button></section>`;
}
selectDay();
