// The UI never follows a URL from release metadata.
const updates80 = (() => {
  let status, timer, inflight = false;
  const busy = () => ["checking", "downloading"].includes(status?.phase);
  const shown = () => dlg.open && !!$("releaseBody");
  function display() {
    const s = status;
    const banner = $("release80");
    banner.hidden = !s.available;
    banner.textContent = s.phase === "pending" ? "更新已就绪 · 查看重启说明" : "观潮 " + s.latest + " 可用　查看更新 ›";
    if (!shown()) return;
    const device = {android: "Android", "macos-arm64": "macOS · Apple 芯片", "windows-x64": "Windows · x64"}[s.device] || "当前平台仅可查看版本";
    const route = {smart:"自动", mirror:"镜像优先", direct:"仅 GitHub"};
    const disabled = busy() ? "disabled" : "";
    const time = s.checked ? new Date(s.checked*1000).toLocaleString("zh-CN",{hour12:false}) : "暂无成功记录";
    const installing = s.phase === "downloaded";
    const ready = s.phase === "pending";
    $("releaseBody").innerHTML = `
      <div class="update-top"><div><strong>观潮 ${esc(s.current)}</strong><div>${esc(device)}</div></div><b>${s.latest ? "已验签 " + esc(s.latest) : "稳定版"}</b></div>
      <h3 role="status">${esc(s.message)}</h3>
      ${s.phase === "downloading" ? `<progress max="100" value="${s.progress}"></progress><small>${esc(s.downloadSource)} · ${s.progress}%</small>` : ""}
      ${s.latest ? `<p class="release-note">${esc(s.notes)}</p>` : ""}
      <div class="update-row"><b>自动检查</b><button id="auto80" role="switch" aria-checked="${s.auto}" ${disabled}>${s.auto?"已开启":"已关闭"}</button></div>
      <div class="update-routes">${Object.entries(route).map(([key,label])=>`<button data-route="${key}" aria-pressed="${(s.mode==="auto"?"smart":s.mode)===key}" ${disabled}>${label}</button>`).join("")}</div>
      <div class="route-list">${Object.entries(s.routes).map(([key,value])=>`<div class="update-row"><span>${esc(key)}</span><span>${esc(value)}</span></div>`).join("")}</div>
      <p class="release-meta">上次成功　${esc(time)}<br>开启后每 6 小时检查一次。镜像仅接收公开版本和文件请求。安装前需要确认。</p>
      ${s.sha256 ? `<details><summary>发布来源与文件校验</summary><p>fengnanrui/Henry-Stock · ${esc(s.source)}<br>Ed25519 签名 · ${(s.size/1048576).toFixed(1)} MB</p><code>SHA-256　${esc(s.sha256)}</code></details>` : ""}
      <div class="update-actions"><button id="check80" ${disabled}>立即检查</button>
      ${s.available && s.device && !ready ? `<button id="get80" class="primary" ${disabled}>${installing ? (phone?"系统安装":"下次启动应用更新") : "下载并校验"}</button>`:""}</div>`;
    $("auto80").onclick=()=>send(s.auto?"manual":"auto");
    $("check80").onclick=()=>send("check");
    for (const b of $("releaseBody").querySelectorAll("[data-route]"))
      b.onclick=async()=>{await send(b.dataset.route);await send("check");};
    if ($("get80")) $("get80").onclick=()=>{
      if(!installing) return send("download");
      if(phone) return phone.installVerified();
      if(confirm("在下次启动时切换到已验签的 "+s.latest+"？本次会话将继续运行，账本保留在原目录。")) send("install");
    };
  }
  function schedule(ms) {
    clearTimeout(timer);
    timer=setTimeout(read, ms);
  }
  async function read() {
    if (inflight) return schedule(1000);
    try {
      const current=await api("update");
      if(!inflight) {
        const changed=JSON.stringify(current)!==JSON.stringify(status);
        status=current;
        if(changed || (shown() && !$("check80"))) display();
      }
    } catch {
      if (shown()) $("releaseBody").textContent="本机引擎暂不可用，正在重试…";
      return schedule(4000);
    }
    schedule(busy()?900:shown()?4000:60000);
  }
  async function send(action) {
    if(inflight)return;
    inflight=true;
    try { await api("update/"+action,"POST"); }
    catch(e){toast(e.message);}
    finally {inflight=false; await read();}
  }
  schedule(5500);
  return {open(){
    dlg.innerHTML='<section class="update-shell"><div class="update-row"><h2>版本更新</h2><button onclick="dlg.close()" aria-label="关闭">关闭</button></div><div id="releaseBody">正在读取版本…</div></section>';
    dlg.showModal();
    if(status) display();
    read();
  }};
})();
