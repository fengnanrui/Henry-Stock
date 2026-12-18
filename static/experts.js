const expertNames = {
  market: "市场监测",
  stock: "个股研究",
  industry: "行业研究",
  macro: "宏观研究",
  meeting: "会议研究",
  advisor: "财富管理",
};
const providers66 = {
  wind: "万得 Alice",
  deepseek: "DeepSeek",
  local: "本地模型",
};
let thread66 = null,
  started66 = 0,
  ticker66;
let consulting = false,
  answer66 = null;
function expertEntry() {
  return `<button class="alice66" id="experts66" onclick="go(15)"><span>${symbol(15)}</span><b>研究助手<small>万得 Alice · 模型复核</small></b><em>打开 ›</em></button>`;
}
function historyHealth() {
  const list = S.routes || [];
  return `<section class="card"><div class="row"><h2>日线分流</h2><button class="link" onclick="go(9)">快照源 →</button></div>
 ${list.length ? table("市场 日线来源 有效请求 均耗时 状态", list.map((x) => row(markets[x.market], esc(x.name), x.hits + "/" + x.requests, x.ms == null ? "—" : x.ms + "ms", x.pause ? "冷却 " + x.pause + "s" : x.busy ? "并发 " + x.busy : x.requests ? "待命" : "未请求")).join("")) : "<p>本轮使用已有日线，暂无新请求。</p>"}
 <p>按市场、并发、成功率和耗时选择来源。每个来源显示最近 50 次请求。校验失败会尝试备用源。仅接收完整的独立序列，避免混用复权口径。</p></section>`;
}
function expertPage() {
  const { rows, issues, count, study } = healthStats();
  const choices = rows
    .slice(4)
    .filter((x) => x.market === "CN")
    .map((x) => `<option value="${x.code}">${esc(x.name)} · ${x.code}</option>`)
    .join("");
  page.innerHTML = `<div class="page66">
 <section class="status7"><div class="row"><h2>研究助手</h2><button onclick="go(14)">检查数据 →</button></div>
 <p>本机分析　·　${count}/${rows.length} 行情项已返回　·　${issues.length} 项待核对</p>
 <small>原有交易计划和风控独立运行。研究助手仅供复核，无法提交委托。</small></section>
 <div class="panes66"><section class="card">
 <h2>选择研究服务</h2><div class="tabs66">${Object.entries(providers66)
   .filter(([k]) => k !== "local" || !phone)
   .map(
     ([k, v]) =>
       `<button id="choose-${k}" onclick="provider66('${k}')">${v}</button>`,
   )
   .join("")}</div>
 <div id="connection66"></div>
 <input type="hidden" id="expert66" value="market">
 <div class="modes66">${Object.entries(expertNames)
   .map(
     ([key, name], i) =>
       `<button data-mode="${key}" onclick="mode66('${key}')">${symbol([10, 1, 7, 12, 6, 5][i])}<span><b>${name}</b><small>${["行情与异动", "公告与财报", "供需与同业", "政策与利率", "业绩会准备", "风险与配置"][i]}</small></span></button>`,
   )
   .join("")}</div>
 <label id="selector66">研究标的<select id="stock66" onchange="thread66=null;preview66()">${choices}</select></label>
 <label>补充问题（可选）<textarea id="question66" oninput="preview66()" maxlength="900" placeholder="例如，哪些证据会推翻当前趋势判断？请列明出处。请勿输入密钥或个人信息。"></textarea></label>
 <p id="thread66" class="note"></p>
 <div class="row"><b>发送前预览</b><button class="link" onclick="preview66()">更新数据</button></div>
 <textarea id="preview66" readonly></textarea>
 <label class="agree66"><input type="checkbox" id="agree66" onchange="allow66()"><span id="agreement66"></span></label>
 <button class="primary" disabled id="send66" onclick="send66()">确认并请求复核</button>
 <p class="note">API Key 仅本次使用。请求失败不会重发，也不会自动改发其他服务。</p></section>
 <div><section class="card response66"><div class="row"><h2>专家复核</h2><button class="link" onclick="answer66=thread66=null;preview66();show66()">清除</button></div>
 <p id="progress66"></p><div id="response66"></div><div id="follow66"></div></section>
 <section class="card"><div class="row"><h2>本机结论</h2><button class="link" onclick="go(13)">均线研究 →</button></div>
 <p class="note">${study ? study.stamp.slice(5, 19).replace("T", " ") + " 北京时间 · " + (study.total - study.skipped.length) + " 只参与历史验证" : "日线评估进行中"}</p>
 ${study ? table("规则 平仓笔数 未交易股数 收益中位数", study.profiles.map((p) => row(esc(p.name), p.trades, p.idle, pct(p.net))).join("")) : ""}
 <p class="note">历史结果包含空仓，不能代替实盘收益。外部结论与本机规则分开展示。</p></section></div></div></div>`;
  provider66("wind");
  show66();
}
function mode66(mode) {
  thread66 = null;
  $("expert66").value = mode;
  preview66();
}
function provider66(name) {
  thread66 = null;
  const box = $("connection66");
  box.dataset.name = name;
  for (const b of document.querySelectorAll(".tabs66 button"))
    b.classList.toggle("selected66", b.id === "choose-" + name);
  const wind = name === "wind";
  box.innerHTML =
    name === "local"
      ? '<label>本机 Ollama 模型<input id="model66" placeholder="输入已安装模型名称" autocomplete="off"></label><p class="note">仅连接本机 127.0.0.1 端口 11434。请使用已下载的本地模型。</p>'
      : `<div class="row"><b>${wind ? "Alice 专家 · A2A" : "DeepSeek · Flash"}</b>${wind ? (phone ? '<button id="windPortal" class="link" onclick="phone.windPortal()">获取 Key ↗</button>' : '<a id="windPortal" href="https://market.windalice.com/#/user/overview" target="_blank" rel="noreferrer noopener">获取 Key ↗</a>') : ""}</div>
 <p class="note">${wind ? "mcp.windalice.com · 需要万得 Alice Market 授权和可用积分" : "api.deepseek.com · 需独立 API 账户"}</p>
 ${wind ? '<button class="link" id="windTest" onclick="windCheck7(this)">检测接口连通性 · 不发送密钥</button><p class="note" id="windResult"></p>' : ""}
 <input type="password" id="key66" placeholder="输入本次 ${providers66[name]} API Key" autocomplete="off" spellcheck="false" autocapitalize="none" oninput="allow66()">`;
  $("agreement66").textContent =
    name === "local"
      ? "我已核对预览内容，同意交给本机模型。"
      : "我同意将预览内容发送给" + providers66[name] + "，可能产生费用。";
  preview66();
}
function preview66() {
  const mode = $("expert66").value,
    personal = mode === "stock" || mode === "industry" || mode === "meeting";
  $("stock66").disabled = !personal;
  $("selector66").hidden = !personal;
  for (const item of document.querySelectorAll(".modes66 button"))
    item.classList.toggle("chosen66", item.dataset.mode === mode);
  $("question66").disabled = !!thread66?.resume;
  $("thread66").textContent = thread66
    ? thread66.resume
      ? "将续接原任务，不会新建问题。"
      : "当前在原会话中追问。切换研究方向可开始新会话。"
    : "";
  $("send66").textContent = thread66?.resume
    ? "确认续接原任务"
    : "确认并请求复核";
  const { rows, count, issues, study } = healthStats();
  const r = rows.find((x) => x.code === $("stock66").value);
  const body = {
    计划: S.handbook && {
      日期: S.handbook.day,
      定档: S.handbook.daytype,
      窗口: S.handbook.phase,
      六问: S.handbook.answers,
      上证线: S.handbook.line,
      候选数: S.handbook.passed,
      止损风险百分比: S.handbook.risk.used,
    },
    快照时间: S.stamp,
    收到报价: count,
    总项: rows.length,
    待核对: issues.length,
    开市状态: S.opened,
    日线复盘时间: study?.stamp,
    股票数: study?.total,
    跳过数量: study?.skipped.length,
    后段验证: study?.profiles,
  };
  if (personal && r)
    body.研究对象 = {
      代码: r.code,
      市场: markets[r.market],
      日线样本: r.count,
      最近日线: r.last,
      数据问题: r.issues,
    };
  const task = {
    market:
      "评估跨市场覆盖、行情时效和交易成本敏感性，区分休市、故障与零交易。",
    stock:
      "围绕所选股票核对近期公告、业绩与风险，列出影响趋势判断的反证和待核实事项。",
    industry:
      "以所选股票为行业研究起点，说明供需、行业催化、同业差异与验证指标。",
    macro: "评估汇率、利率和重要宏观事件对三个市场的潜在影响，明确时间窗口。",
    meeting:
      "围绕该公司最新公开业绩和公告，准备业绩会问题，区分管理层已披露信息与待确认假设。",
    advisor:
      "从投资者教育角度解读集中度、流动性与跨市场汇率风险，不推断个人持仓或风险承受能力。",
  }[mode];
  $("preview66").value =
    "请以金融研究复核员身份工作，仅输出文本，不执行任何操作、不创建订阅或交易。" +
    task +
    ($("question66").value.trim()
      ? "\n补充关注：" + $("question66").value.trim()
      : "") +
    "\n区分原始事实、推断和缺失项。外部信息标注来源与日期，不能核实的标明未知。给出需要核对的三项证据，不提供买卖指令、目标价或收益承诺。\n本机统计逐股独立验证，单边成本 0.10%，含空仓。trades 为平仓笔数，idle 为未交易股票数，net 和 draw 为收益与最大回撤中位数（%），不是组合收益。\n" +
    JSON.stringify(body, null, 2);
  if (thread66?.resume)
    $("preview66").value = "仅向万得发送原任务和会话标识，查询未完成的研究。";
  $("agree66").checked = false;
  allow66();
}
function allow66() {
  $("send66").disabled =
    consulting ||
    !$("agree66").checked ||
    ($("key66") && !$("key66").value.trim());
}
function show66() {
  if (tab !== 15) return;
  $("progress66").textContent = consulting
    ? "专家处理中 · " +
      Math.floor((Date.now() - started66) / 1000) +
      " 秒。可切换页面。"
    : answer66?.title || "尚未请求外部服务";
  $("response66").textContent = consulting
    ? "本机计算和行情采集继续运行。"
    : answer66?.text ||
      "选择研究方向，确认预览内容后再发送。这里会展示返回的正文；不会运行模型返回的指令。";
  $("follow66").innerHTML =
    answer66?.context && !consulting
      ? `<button class="primary" id="followBtn66" onclick="follow66()">${answer66.status === "interrupted" ? "续接原任务" : "继续追问"}</button> <button onclick="thread66=answer66=null;preview66();show66()">结束会话</button>`
      : "";
  allow66();
}
function follow66() {
  const a = answer66;
  provider66("wind");
  $("expert66").value = a.mode;
  if (a.code) $("stock66").value = a.code;
  thread66 = {
    context: a.context,
    resume: a.status === "interrupted" ? a.task : "",
  };
  $("question66").value = "";
  preview66();
  $("key66").focus();
}
async function send66() {
  if (consulting || $("send66").disabled) return;
  const provider = $("connection66").dataset.name;
  const mode = $("expert66").value;
  const body = {
    provider,
    mode,
    model: $("model66")?.value.trim() || "",
    key: $("key66")?.value.trim() || "",
    prompt: $("preview66").value,
    confirmed: true,
    ...(provider === "wind" && thread66 ? thread66 : {}),
  };
  if ($("key66")) $("key66").value = "";
  $("agree66").checked = false;
  const selected = $("stock66").value;
  consulting = true;
  started66 = Date.now();
  ticker66 = setInterval(show66, 1000);
  document
    .querySelector(".response66")
    .scrollIntoView({ behavior: "smooth", block: "start" });
  show66();
  const title =
    providers66[provider] +
    " · " +
    expertNames[mode] +
    " · " +
    new Date().toLocaleTimeString();
  try {
    const r = await api("consult", "POST", body);
    answer66 = {
      mode,
      code: selected,
      status: r.status,
      task: r.task,
      context: r.context,
      title:
        title +
        (!r.ok
          ? " · 未完成"
          : r.status === "interrupted"
            ? " · 连接中断"
            : r.status === "input-required"
              ? " · 待补充"
              : " · 已完成"),
      text: r.ok ? r.answer : r.error + "。本机分析继续可用。",
    };
  } catch {
    answer66 = {
      title: title + " · 状态未知",
      text: "连接中断，请在服务商处核实。未自动重发。",
    };
  } finally {
    clearInterval(ticker66);
    thread66 = null;
    if (tab === 15) preview66();
    body.key = "";
    consulting = false;
    show66();
  }
}

async function windCheck7(el) {
  el.disabled = true;
  const target = $("windResult");
  target.textContent = "检测中…";
  try {
    const x = await api("wind-check", "POST");
    target.textContent =
      (x.status ? "HTTP " + x.status + " · " : "") +
      (x.ok
        ? "已连到万得服务。未提交密钥，尚未验证专家权限或积分。"
        : "服务暂不可用。请检查联网状态，仍可使用本机六问和选股。");
  } catch {
    target.textContent = "本地服务不可用";
  } finally {
    el.disabled = false;
  }
}
