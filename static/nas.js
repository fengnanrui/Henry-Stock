// The paired device holds its own secret. The web view never reads it back.
const paired9 = () => S?.nas?.mode === "nas";
function nasStatus9() {
  const n = S.nas;
  const el = $("nas9");
  if (!el) return;
  const online = paired9() && n.connected && !n.stale;
  el.className = paired9() ? (online ? "linked" : "paused") : "";
  el.textContent = paired9()
    ? (online ? "NAS 已同步" : n.connected ? "NAS 行情暂停" : "NAS 未连接")
    : "本机独立 · 连接 NAS";
  const note = $("nas-note");
  if (note) {
    note.hidden = !paired9() || online;
    note.textContent = !note.hidden
      ? (n.error || "NAS 暂无新鲜行情") + "。仅供回看，期间可能漏报。" +
        (n.last ? "上次同步 " + clock82(n.last) : "") : "";
  }
}
function nasPanel9(){
  const n=S.nas, active=paired9();
  const date=n?.last?.slice(0,19).replace("T"," ");
  const details = active
    ? Object.entries(markets).map(([m,title])=>{
      const q=S.universe?.markets?.[m];
      return '<div><small>'+title+'</small><strong>'+(q?fmt(q.read,0)+' / '+fmt(q.total,0):"—")+
        '</strong><small>'+(q?esc(q.day)+' · '+q.plans.length+' 份计划':"等待主端")+'</small></div>';
    }).join("") : "";
  return `<section class="card nas-panel"><div class="row"><h2>${active?"NAS 主端":"NAS 同步"}</h2>
    ${tag(active ? n.connected ? n.stale?"行情暂停":"已连接":"等待重连":"本机独立", active && n.stale ? "warn":"blue")}</div>
    ${active?'<p class="note">最后同步　'+esc(date||"等待首次同步")+'　北京时间</p><div class="nas-counts">'+details+'</div>':""}
    <p class="note">${active?"选股、候补、计划和买卖提醒均来自 NAS。本机策略、自设价格条件和模拟下单暂停，断线保留最后快照。":"配对后，三端读取同一份 NAS 计划。本机账本和账户配置保留在设备上，随时可切回独立模式。"}</p>
    <div class="nas-controls"><button class="primary" onclick="connect9()">${active?"更换配对码":"连接 NAS"}</button>
    ${active?'<button onclick="local9()">切回本机独立运行</button>':""}</div></section>`;
}
function connect9() {
  dlg.innerHTML = `<div class="row"><h2>连接观潮 NAS</h2><button onclick="dlg.close()">取消</button></div>
    <p class="note">请先连入 NAS 所在的 Tailscale 私网。每台设备使用单独的配对码，请勿分享或上传。</p>
    <label class="nas-entry">设备配对码<input type="password" autocapitalize="off" autocomplete="off" spellcheck="false" maxlength="4096" id="nas-key" placeholder="粘贴 GC9 开头的完整配对码"></label>
    <p class="note" id="nas-result" role="status"></p><button class="primary" id="nas-submit" onclick="save9(true)">验证并同步</button>`;
  dlg.onclose=()=>{ if($("nas-key")) $("nas-key").value=""; dlg.onclose=null; };
  dlg.showModal();
}
function local9(){
  dlg.innerHTML='<div class="row"><h2>切换到本机</h2><button onclick="dlg.close()">取消</button></div><p>本机将恢复独立选股和提醒，结果可能与 NAS 不同。NAS 继续运行，本机已同步的记录会保留。再次连接需要配对码。</p><p id="nas-result" role="status"></p><button id="nas-submit" class="primary" onclick="save9(false)">确认切换</button>';
  dlg.showModal();
}
async function save9(pair){
  const btn=$("nas-submit"), result=$("nas-result");
  if (pair && !$("nas-key").value.trim()) {result.textContent="请填写配对码"; return;}
  btn.disabled=true;
  result.textContent=pair?"正在验证主端…":"正在恢复本机…";
  try{
    await api(pair?"nas/pair":"nas/local","POST",pair?{code:$("nas-key").value.trim()}:{});
    if(dlg.contains(btn)) dlg.close();
    await sync(); update();
    toast(pair?"已连接 NAS":"已切换到本机");
  }catch(e){result.textContent=e.message;btn.disabled=false;}
}
