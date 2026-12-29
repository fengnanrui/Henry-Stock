// The engine runs both books regardless of the foreground view.
let strategyMode = localStorage.getItem("strategyMode") || "original";
function selectStrategy(key) {
  strategyMode = key;
  localStorage.setItem("strategyMode", key);
  render7();
}
async function v1Action(action, key) {
  try {
    await api("v1/" + action + "/" + S.v1.day + "/" + key, "POST");
    await sync();
    render7();
  } catch (e) { toast(e.message); }
}
function strategyView(original) {
  if (tab === 6 || !S.v1) return original();
  const v = S.v1, alerts = v.alerts || [], positions = Object.entries(v.book);
  const past = v.day && v.day !== S.today;
  const readOnly = paired9() || past;
  const pending = past || S.nas?.stale ? 0 : alerts.filter(a=>a.priority===0 && !a.ack).length;
  const menu = '<div class="strategySwitch">' +
    tabs7({original:"原策略", v1:"指令集 V1", compare:"双策略对比"},strategyMode,"selectStrategy")+
    (pending ? button7("V1 紧急 "+pending,"selectStrategy('v1')","critical") : paired9() ? "<small>NAS · 只读模拟</small>" : "<small>独立模拟 · 同时运行</small>") + "</div>";
  if (strategyMode==="original") return menu + original();
  const c=v.counts||{}, r=v.ranked||[], base=v.baseline?.day===v.day?v.baseline?.inputs:null;
  const b=v.breadth, market=v.market, orders=v.orders||[];
  const total=positions.reduce((n,[,p])=>n+p.weight,0);
  const risk=positions.reduce((n,[,p])=>n+p.weight*Math.max(0,1-p.stop/p.cost),0);
  const stats = entries=>'<div class="dualStats">'+entries.map(([k,n])=>tile7(k, n??"—")).join("")+"</div>";
  const hero = '<section class="lead70 dualHero"><div class="row"><b>沪深 · 指令集 V1</b><span>'+esc(v.day||"等待交易日")+'</span></div><h2>'+
    esc(past?"历史记录":v.phase||"准备行情")+'　'+(market ? (v.cap===0?"E":market.tier)+" 档 · 上限 "+(v.cap??market.cap)+"%" : "待 09:25 定档")+
    '</h2><div>'+esc(past?"最近一次定档，仅供回看":v.progress)+'</div><div>'+esc(v.blocks?.join(" · ") || (v.at?"按条件监测 · "+clock82(v.at):"盘前仅核验数据"))+'</div></section>';
  const reminder=box7("提醒与收盘汇总", alerts.length ? alerts.slice().reverse().map(a=>
    '<div class="dualAlert"><b class="p'+a.priority+'">P'+a.priority+'</b><div>'+esc(a.code)+" · "+esc(a.msg)+
    "<br><small>"+esc(a.time)+" · #"+a.rule+" · "+(a.sent?(a.repeat?"已复提醒":"已入提醒队列"):"静默汇总")+"</small></div>"+
    (a.ack?"已处理":readOnly?"只读":button7("已处理","v1Action('ack',"+a.id+")"))+"</div>").join(""):'<p class="note">暂无触发。紧急提醒 5 分钟未处理会再提醒一次。</p>');
  const funnel=box7("从全市场到候选",stats([["原始报价",c.input],["基础池",c.l1],["股东户数通过",c.r12],["财务筹码通过",c.l2],["技术通过",c.l3],["资金确认",c.l4]])+
    '<p class="note">东财披露 · F10 补齐 '+(c.recovered??"—")+' 只 · 核验缺项 '+(c.missing??"—")+' 只。腾讯报价及日线，腾讯 / 东财主力资金，新浪分钟线。缺项不放行。</p>'+
    (c.gaps?'<p class="note">'+Object.entries(c.gaps).slice(0,12).map(([k,v])=>esc(k+' '+v)).join(' · ')+'</p>':'')+
    table("股票 结果 前日/前二日主力(亿) 财报期 户数降幅 竞价 龙头例外",Object.entries(v.pool).map(([k,x])=>row(esc(x.name)+" "+esc(k),esc(v.checks?.[k]||"等待复核"),(v.previous?.[k]||[]).map(n=>fmt(n,3)).join(" / ")||"—",esc(x.period),pct(x.holders[1]),pct(v.auction?.[k]),
      readOnly?(v.leaders.includes(k)?"已标记":"—"):/^[a-z]{2}\d{6}$/.test(k)?button7(v.leaders.includes(k)?"取消龙头":"标为龙头","v1Action('leader','"+k+"')"):"—")).join(""))+
    '<small>仅手动标记的龙头可在涨幅恰为 9% 时入选，仓位上限 3%。</small>');
  const plans=box7("买点计划 · 强度前两名可开仓",r.length?r.map((x,i)=>{
    const band=(p,m,n)=>fmt(p*m)+"–"+fmt(p*n);
    return '<div class="dualPlan"><div class="row"><b>'+(i+1)+'　'+esc(x.name)+'　'+esc(x.code)+'</b>'+tag(fmt(x.bp)+" bp","blue")+'</div>'+
      '<p>现价 '+fmt(x.px)+' · '+esc(clock82(x.stamp))+' · 主力 '+fmt(x.net)+' 亿 / 流通 '+fmt(x.floatCap)+' 亿</p>'+
      table("买点 触发区间或条件 首仓 失效条件",
        row("B1 首踩",band(x.ma5,.99,1.005),"4%","收破 "+fmt(x.ma10))+
        row("B2 首踩",band(x.ma10,.98,1.01),"3%","收破 "+fmt(x.ma20))+
        row("B3 金叉","MA10 上穿 MA30","3%","均线下穿")+
        row("B4 底分型",fmt(Math.min(x.ma20,x.ma30))+"–"+fmt(Math.max(x.ma20,x.ma30)),"2%",x.limit?"收破 "+fmt(x.limit):"无有效涨停日"))+'</div>';
  }).join(""):'<p class="note">尚无资金确认的候选。09:25 初筛，10:00 复核，满足条件后才生成计划。</p>');
  const ledger=box7("模拟仓位与保护线",stats([["持仓",fmt(total)+"%"],["风险 / 上限 2%",fmt(risk)+"%"],["今日买入",orders.filter(x=>x.side==="买").length+" / 2"],["今日卖出",orders.filter(x=>x.side==="卖").length+" / 3"]])+
    table("持仓 权重 成本 保护价 最新价 状态",positions.map(([k,p])=>row(esc(p.name),fmt(p.weight)+"%",fmt(p.cost),fmt(p.stop),fmt(p.last),esc(v.pending?.[k]?.reason|| (p.minuteReady?"监测中":"分钟线待核")))).join(""))+
    table("时刻 代码 动作 权重 价格 依据",orders.map(x=>row(esc(x.time),esc(x.code),esc(x.side),fmt(x.weight)+"%",fmt(x.price),esc(x.reason))).join("")));
  const regime=box7("市场条件",stats([["前收涨停 / 跌停",base?base.up+" / "+base.down:null],["成交额 · 亿",fmt(base?.amount)],["上证 / MA20",base?fmt(base.sh)+" / "+fmt(base.ma):null],["盘中涨停 / 跌停",b?b.up+" / "+b.down:null]])+
    '<p class="note">09:25 按上一交易日完整数据定档，盘中复查涨跌停。竞价涨停估计 '+(v.estimate?v.estimate.up+" 家，双边同价样本 "+v.estimate.valid+" 只 · "+esc(clock82(v.estimate.at)):"暂无有效双边同价样本")+' · 指数竞价 '+fmt(v.auction?.sh000001)+'% · 定档 '+esc(clock82(v.locked))+' · 最近复核 '+esc(clock82(v.at))+'。仅本地模拟，保护线不会发往券商。</p>');
  if(strategyMode==="compare"){
    const orig=S.universe?.markets?.CN||{}, ps=[...(orig.plans||[]),...(orig.ended||[])].filter(p=>p.day===v.day);
    const overlap=r.filter(x=>ps.some(p=>p.code===x.code));
    return menu + box7("同日对比 · 沪深",table("观察项 原策略 V1",
      row("当日计划（含已结束）",ps.length,r.length)+row("突破观察 / 模拟买入",ps.filter(p=>p.phase==="triggered"||p.phase==="stop"||p.phase==="target").length,orders.filter(x=>x.side==="买").length)+
      row("止盈止损 / 模拟卖出",ps.filter(p=>["stop","target"].includes(p.phase)).length,orders.filter(x=>x.side==="卖").length))+
      '<p>交集　'+(overlap.map(x=>esc(x.name)).join("、")||"暂无")+'</p><small>原策略观察突破，V1 跟踪独立模拟仓位。数量不能代表收益。港股、美股仅运行原策略。</small>')+hero+plans+world82("plan");
  }
  const sections={1:[funnel,plans,regime,ledger,reminder],2:[plans,ledger,regime,reminder,funnel],10:[reminder,plans,ledger,funnel,regime],0:[regime,ledger,reminder,plans,funnel]};
  return menu+hero+sections[tab].join("");
}
