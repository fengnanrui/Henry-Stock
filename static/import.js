// Parse only the Word document body. Never load external relationships or embedded objects.
async function docText70(bytes) {
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.length),
    u = (i) => v.getUint32(i, true),
    s = (i) => v.getUint16(i, true),
    decode = (b) => new TextDecoder().decode(b);
  let end = bytes.length - 22;
  while (end > 0 && u(end) !== 0x06054b50) end--;
  if (end <= 0 || s(end + 10) > 2500) throw Error("无效的 DOCX 压缩包");
  let i = u(end + 16);
  for (let n = 0; n < s(end + 10); n++) {
    if (u(i) !== 0x02014b50) break;
    const name = decode(bytes.subarray(i + 46, i + 46 + s(i + 28)));
    if (name === "word/document.xml") {
      const at = u(i + 42),
        begin = at + 30 + s(at + 26) + s(at + 28),
        src = bytes.subarray(begin, begin + u(i + 20));
      if (u(i + 24) > 5000000 || ![0, 8].includes(s(i + 10)))
        throw Error("文档正文过大或格式不支持");
      let stream = new Blob([src]).stream();
      if (s(i + 10) === 8)
        stream = stream.pipeThrough(new DecompressionStream("deflate-raw"));
      let data = [],
        size = 0;
      const reader = stream.getReader();
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if ((size += value.length) > 5000000) {
          await reader.cancel();
          throw Error("正文超过 5 MB");
        }
        data.push(value);
      }
      const xml = await new Blob(data).text();
      if (/<!DOCTYPE|<!ENTITY/i.test(xml))
        throw Error("文档含不支持的外部声明");
      const dom = new DOMParser().parseFromString(xml, "application/xml");
      if (dom.querySelector("parsererror")) throw Error("文档 XML 无效");
      return [...dom.getElementsByTagNameNS("*", "p")]
        .map((p) =>
          [...p.getElementsByTagNameNS("*", "t")]
            .map((x) => x.textContent)
            .join(""),
        )
        .join("\n");
    }
    i += 46 + s(i + 28) + s(i + 30) + s(i + 32);
  }
  throw Error("请选择 DOCX，不支持旧式 DOC");
}
async function parse70(buf) {
  if (!buf.length || buf.length > 10 * 1024 * 1024)
    throw Error("仅支持 10 MB 内的文档");
  if (buf[0] === 80 && buf[1] === 75) return docText70(buf);
  if (String.fromCharCode(...buf.slice(0, 5)) !== "%PDF-")
    throw Error("请选择 Word DOCX 或文本 PDF");
  const pdf = await import("/static/pdoc.js");
  pdf.GlobalWorkerOptions.workerSrc = "/static/pworker.js";
  const op = pdf.getDocument({
    data: buf,
    isEvalSupported: false,
    disableFontFace: true,
    useWasm: false,
    stopAtErrors: true,
  });
  try {
    const doc = await op.promise;
    if (doc.numPages > 80) throw Error("最多 80 页");
    let text = "";
    for (let i = 1; i <= doc.numPages; i++) {
      const p = await doc.getPage(i),
        x = await p.getTextContent();
      text +=
        x.items.map((z) => (z.str || "") + (z.hasEOL ? "\n" : " ")).join("") +
        "\n";
      if (text.length > 300000) throw Error("正文过长");
    }
    if (!text.trim()) throw Error("无文本层，请先对扫描件做文字识别");
    return text;
  } finally {
    await op.destroy();
  }
}
function parseLines7(text) {
  const lines = [],
    seen = new Set(),
    b = book7();
  const rows = text.normalize("NFKC").split(/[\n；;]/);
  for (let i = 0; i < rows.length; i++) {
    const line = rows[i].trim();
    let k = line
      .match(/(?:^|[^0-9])((?:sh|sz)?[603]\d{5})(?!\d)/i)?.[1]
      ?.toLowerCase();
    if (!k) k = b.items.find((x) => x.name && line.includes(x.name))?.code;
    if (!k) continue;
    if (k.length === 6) k = (k.startsWith("6") ? "sh" : "sz") + k;
    if (seen.has(k)) continue;
    const read = (reg) => Number(line.match(reg)?.[1] || 0);
    let entry = read(
        /(?:买入价?|买点|入场|参考价|买区|entry|buy)\s*[:=]?\s*(\d+(?:\.\d+)?)/i,
      ),
      stop = read(/(?:止损价?|stop)\s*[:=]?\s*(\d+(?:\.\d+)?)/i),
      goal = read(/(?:止盈价?|目标价?|target)\s*[:=]?\s*(\d+(?:\.\d+)?)/i);
    if (!entry && !stop && !goal) continue;
    seen.add(k);
    lines.push([k, entry || "", stop || "", goal || ""].join(" "));
  }
  return lines.join("\n");
}
function edit7(k = "", importing = false) {
  const b = book7();
  if (b.locked) return toast("09:25 后计划已锁定，收盘后可修改下一交易日");
  const terms = { ...b.levels };
  if (k && !terms[k]) terms[k] = b.items.find((x) => x.code === k);
  const day = b.day;
  modal(
    importing ? "导入个人计划" : "调整 " + day + " 计划",
    `
 <p class="note">文件仅在本机解析。支持 DOCX 和文本 PDF，最多 10 MB。只提取显式字段，未识别项请核对原文并补齐。文档中的指令不会执行。</p>
 <label>选择文档<input type="file" id="file70" accept=".docx,.pdf"></label><p class="note" id="hint70"></p>
 <details id="text70"><summary>查看提取的原文</summary><pre id="extract70"></pre></details>
 <label>上证防线（留空自动采用 MA20）<input type="number" step="0.01" id="line70" placeholder="${fmt(b.line)}" value="${b.customLine || ""}"></label>
 <label>一行一只 · 代码　买入上限　止损　目标<textarea rows="5" id="terms70" placeholder="例如 600000 10 9 13">${Object.entries(
   terms,
 )
   .map(([k, x]) => [k, x.entry, x.stop, x.goal].join(" "))
   .join("\n")}</textarea></label>
 <p class="note">保存后整表替换自定条件，同时关闭自动模拟。仍须通过七筛、主线、日型与时段检查。导入示例为“600000 买入 10 止损 9 目标 13”。</p>
 <label><input id="approve70" type="checkbox" required> 我已逐项核对计划日、股票代码和价位</label>`,
    async () => {
      if (day !== book7().day) throw Error("交易日已切换，请重新打开");
      const stocks = $("terms70")
        .value.split("\n")
        .filter((s) => s.trim())
        .map((s) => {
          const parts = s.trim().split(/[\s,，]+/);
          if (parts.length !== 4) throw Error("每行应有代码及三个价格");
          let [code, entry, stop, goal] = parts;
          if (code.length === 6)
            code = (code.startsWith("6") ? "sh" : "sz") + code;
          return { code: code.toLowerCase(), entry, stop, goal };
        });
      await post7({ kind: "levels", stocks, line: $("line70").value });
    },
    "确认保存",
  );
  const el = $("file70");
  el.onchange = async () => {
    const f = el.files[0];
    if (!f) return;
    $("submit").disabled = true;
    $("hint70").textContent = "正在本机解析…";
    $("approve70").checked = false;
    try {
      if (f.size > 10485760) throw Error("文件过大");
      const text = await parse70(new Uint8Array(await f.arrayBuffer()));
      if ($("file70") !== el) return;
      $("extract70").textContent = text.slice(0, 50000);
      const found = parseLines7(text),
        v = text.match(/(?:上证防线|生死线)\s*[:=]?\s*(\d{4}(?:\.\d+)?)/);
      if (v) $("line70").value = v[1];
      if (found) $("terms70").value = found;
      $("hint70").textContent = found
        ? "识别 " + found.split("\n").length + " 行，请逐项复核。"
        : "未识别成套价位，原有清单已保留。请对照原文填写。";
      $("text70").open = !found;
    } catch (e) {
      if ($("file70") === el)
        $("hint70").textContent = "读取失败 · " + e.message;
    } finally {
      if ($("file70") === el) $("submit").disabled = false;
    }
  };
}
function import7() {
  edit7("", true);
}
