const phone = window.Handset,
  calls = new Map();
let callID = Math.floor(Math.random() * 10000000);
function mobileDone(id, [status, data]) {
  const c = calls.get(id);
  if (!c) return;
  calls.delete(id);
  if (status >= 400)
    c.reject(
      new Error(
        typeof data.detail === "string" ? data.detail : "参数无效，请检查输入",
      ),
    );
  else c.resolve(data);
}
function onPhone(url, method, payload) {
  return new Promise((resolve, reject) => {
    const id = ++callID;
    calls.set(id, { resolve, reject });
    phone.send(id, method, "/api/" + url, JSON.stringify(payload) ?? "");
  });
}
async function exportPlan(i) {
  if (!phone) {
    location.href = "/api/export/" + i;
    return;
  }
  phone.save(JSON.stringify(await api("export/" + i), null, 2));
}
function phoneBack() {
  if (dlg.open) {
    dlg.close();
    return true;
  }
  if (tab !== 10) {
    go(10);
    return true;
  }
  return false;
}
