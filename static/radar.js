let direction = "buy",
  region = "ALL";
const directions = { buy: "买入观察", sell: "卖出提醒", wait: "暂不操作" };
function symbol(i) {
  return (
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' +
    icons[i] +
    '"/></svg>'
  );
}
function footnav(i) {
  const a = [10, 1, 0, 6, 11],
    labels = ["买卖提示", "选股", "盯盘", "研究", "更多"];
  $("dock").innerHTML = a
    .map(
      (id, n) =>
        `<button class="${id === i || (id === 11 && !a.includes(i)) ? "here" : ""}" onclick="go(${id})">${symbol(id)}${labels[n]}</button>`,
    )
    .join("");
}
function hub() {
  page.innerHTML = `<section class="box card"><div class="row"><h2>观潮 <small>8.0.1</small></h2>${tag("独立模拟 · 研究记录", "blue")}</div><div class="hubgrid">${[10, 1, 0, 2, 4, 5, 6, 7, 3, 8, 12, 13, 14, 15, 9].map((i) => `<button onclick="go(${i})">${symbol(i)}${names[i]}</button>`).join("")}</div></section>
 <section class="card"><div class="row"><h2>版本与更新</h2><button class="primary" onclick="updates80.open()">检查更新</button></div><p class="note">观潮 8.0.1 · 自动检测、镜像回退与签名校验</p></section>
 <section class="card"><h2>提醒与数据</h2><p class="note">${phone ? "后台监测需要允许通知，系统可能限制后台时长。" : "浏览器提醒需要保持页面打开并允许通知。"}自设价格提醒与交易计划分别记录。</p><div class="row"><button onclick="notify()">${phone ? (phone.active() ? "停止后台" : "后台监测") : "开启通知"}</button><button class="primary" onclick="go(9)">检查行情来源</button></div></section>`;
}
