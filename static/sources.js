function quoteInfo(r) {
  const s = S.sources.find((x) => x.id === r.provider);
  const age = Math.max(
    0,
    Math.floor((Date.now() - Date.parse(r.stamp)) / 1000),
  );
  const open = S.opened[r.market];
  const label = r.conflict
    ? "价差异常"
    : !open
      ? "休市"
      : age >= 60
        ? Math.floor(age / 60) + " 分前"
        : age + " 秒前";
  return (
    '<small class="' +
    (r.conflict || (open && age > S.fresh) ? "bad" : "") +
    '">' +
    esc(s?.name || "待采集") +
    " · " +
    label +
    "</small>"
  );
}
async function preference(mode) {
  await api("sources/" + mode, "POST");
  await sync();
  update();
  toast("已保存，下一次采集时生效");
}
function providersPage() {
  const ss = S.sources.filter((x) => x.n || x.used);
  const rows = Object.values(S.rows);
  const summary = Object.entries(markets)
    .map(([k, m]) => {
      const group = rows.filter((r) => r.market === k);
      const valid = group.filter(
        (r) =>
          !r.conflict && Date.now() - Date.parse(r.stamp) <= S.fresh * 1000,
      );
      const ok = S.opened[k];
      return (
        "<div><small>" +
        m +
        "　" +
        (ok ? "交易中" : "休市") +
        "</small><strong>" +
        (S.old
          ? "暂停"
          : ok
            ? valid.length + " / " + group.length
            : group.length + " 项") +
        "</strong><small>" +
        (ok ? "时效合格 / 已收到" : "最近报价") +
        "</small></div>"
      );
    })
    .join("");
  const conflicts = rows.filter((r) => r.conflict);
  const cards = ss
    .map((x) => {
      const l = x.last;
      const state = !x.enabled
        ? "未配置"
        : !l
          ? "待采集"
          : !l[2]
            ? "无有效数据"
            : l[2] < l[3]
              ? "部分可用"
              : "连接正常";
      const color =
        !x.enabled || !l ? "" : !l[2] || l[2] < l[3] ? "amber" : "good";
      const history = x.series
        .map((v) => '<i class="' + (v ? "pass" : "fail") + '"></i>')
        .join("");
      return `<article class="card route"><div class="row"><h2>${esc(x.name)}</h2>${tag(state, color)}</div>
  <small>${esc(x.host)}</small><p>${esc(x.desc)}</p>
  <div class="row"><strong>${x.rate == null ? "—" : x.rate + "%"}</strong><div class="pulses">${history}</div></div>
  <div class="row"><small>最近 ${x.n} 轮可用率</small><small>${l ? l[1] + " ms · " + l[2] + "/" + l[3] : "—"}</small></div>
  ${x.live?.[1] ? `<small>上轮开市报价时效合格 ${x.live[0]} / ${x.live[1]}</small>` : ""}
  <div class="row bottomline"><small>${l ? new Date(l[0] * 1000).toLocaleTimeString("zh-CN", { hour12: false }) : x.enabled ? "等待采集时段" : phone ? "桌面选配源" : "仅用本机环境变量"}</small>
  <b>${x.wait && ["qq", "sina", "lb", "alpaca", "board", "trends", "bulk", "yahoo", "flow"].includes(x.id) ? "退避 " + x.wait + " 秒" : x.used ? "采用 " + x.used + " 项" : l?.[4] ? esc(l[4]) : ""}</b></div></article>`;
    })
    .join("");
  if (!$("provider-body"))
    page.innerHTML = `<div class="toolbar"><h2>行情设置</h2><label>快照偏好　<select id="preference" onchange="preference(this.value)"><option value="auto">自动择优</option><option value="qq">优先腾讯</option><option value="sina">优先新浪</option></select></label><button class="primary" onclick="refresh()">立即采集</button></div><div id="provider-body"></div>`;
  if (document.activeElement !== $("preference"))
    $("preference").value = S.preference;
  $("preference").parentElement.hidden=paired9();
  $("preference").disabled=paired9();
  $("preference").closest(".toolbar").querySelector("button").textContent=paired9()?"同步 NAS":"立即采集";
  $("provider-body").innerHTML = nasPanel9() +
    `<div class="market-health">${summary}<div><small>异常价差</small><strong>${conflicts.length}</strong><small>已暂停相关触发</small></div></div>
 <p class="note">交易时段按交易所时间计算，超过 ${S.fresh} 秒或跨源相差超 1%（相隔 5 秒内）暂停相关触发。自动模式优先新鲜的授权报价。<button class="link" onclick="go(1)">查看逐股来源 →</button></p>
 ${conflicts.length ? '<p class="banner warn">需核对 ' + conflicts.map((x) => esc(x.name)).join("、") + "</p>" : ""}
 ${flowPanel71(S.handbook)}
 <div class="routes">${Object.entries(S.handbook?.feeds || {})
   .map(
     ([k, x]) =>
       `<article class="card route"><h2>${esc(k)}</h2><small>${esc(x.domain)}</small><p>${x.error ? "补采中 · " + esc(x.error) : "已返回"}　${x.hits}/${x.n} 次</p><small>${x.time}　·　${x.ms} ms</small></article>`,
   )
   .join("")}${cards}</div>
 <p class="note">每轮至少返回一项可解析数据计为可用，最多统计 100 轮。短条显示最近 24 轮，右端最新。毫秒为请求耗时，右侧为有效项 / 请求项。休市和非采集时段保留上次结果，连接正常不保证行情实时。授权源配置见部署说明。</p>`;
}
