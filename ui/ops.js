/* 轻量运维工具栏：路由预检、30天统计、多API Key管理、导出脱敏诊断包 */
(function () {
  "use strict";

  function el(id) {
    return document.getElementById(id);
  }

  function esc(val) {
    return String(val == null ? "" : val).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[ch];
    });
  }

  function setStatus(id, html) {
    var node = el(id);
    if (node) node.innerHTML = html;
  }

  async function reqJson(url, opts) {
    var res = await fetch(url, opts);
    var data = await res.json();
    if (!res.ok) throw new Error((data && (data.error || data.message)) || ("HTTP " + res.status));
    return data;
  }

  window.opsPreviewRoute = async function () {
    var model = (el("opsRouteModel") && el("opsRouteModel").value || "").trim() || "auto/image-best";
    var strategy = (el("opsRouteStrategy") && el("opsRouteStrategy").value || "").trim() || "balanced";
    setStatus("opsOutput", "正在预检路由...");
    try {
      var data = await reqJson("/api/v1-gateway/route-preview?model=" + encodeURIComponent(model) + "&strategy=" + encodeURIComponent(strategy));
      var r = data.route || {};
      setStatus("opsOutput", "<div><strong>决策：</strong>" + esc(r.reason || "-") + "</div>");
    } catch (e) {
      setStatus("opsOutput", "<span style='color:var(--danger,#dc2626)'>预检失败：" + esc(e.message) + "</span>");
    }
  };

  window.opsLoadAnalytics = async function () {
    setStatus("opsOutput", "正在加载 30 天统计...");
    try {
      var data = await reqJson("/api/v1-gateway/analytics?days=30");
      var a = data.analytics || {};
      var s = (a.summary && a.summary.last_30d) || {};
      var k = a.by_kind || {};
      setStatus(
        "opsOutput",
        "<div><strong>近30天：</strong>总计 " + esc(s.total || 0) +
        "（成功 " + esc(s.succeeded || 0) + " / 失败 " + esc(s.failed || 0) + " / 取消 " + esc(s.cancelled || 0) +
        "，成功率 " + esc(s.success_rate == null ? "-" : s.success_rate + "%") + "）</div>" +
        "<div><strong>模态：</strong>图片 " + esc(k.image || 0) + " / 视频 " + esc(k.video || 0) + " / 音频 " + esc(k.audio || 0) +
        " · 自动容灾成功 " + esc(a.failover_succeeded || 0) + " 次</div>" +
        "<div style='opacity:.75;font-size:11px'>" + esc(a.cost_note || "") + "</div>"
      );
    } catch (e) {
      setStatus("opsOutput", "<span style='color:var(--danger,#dc2626)'>统计加载失败：" + esc(e.message) + "</span>");
    }
  };

  window.opsDownloadDiagnostics = async function () {
    setStatus("opsOutput", "正在生成脱敏诊断包...");
    try {
      var data = await reqJson("/api/v1-gateway/diagnostics");
      var blob = new Blob([JSON.stringify(data.diagnostics || data, null, 2)], { type: "application/json;charset=utf-8" });
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = "prismgate-diagnostics.json";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      setStatus("opsOutput", "已导出脱敏诊断包 <code>prismgate-diagnostics.json</code>。");
    } catch (e) {
      setStatus("opsOutput", "<span style='color:var(--danger,#dc2626)'>导出失败：" + esc(e.message) + "</span>");
    }
  };

  window.opsLoadKeys = async function () {
    try {
      var data = await reqJson("/api/v1-gateway/keys");
      var list = data.keys || [];
      if (!list.length) {
        setStatus("opsKeysList", "<span style='opacity:.7'>暂无子 API Key</span>");
        return;
      }
      var html = list.map(function (k) {
        var btn = k.revoked
          ? "<span style='opacity:.6'>已吊销</span>"
          : "<button class='btn btn-sm' type='button' onclick='opsRevokeKey(\"" + esc(k.id) + "\")'>吊销</button>";
        return "<div style='display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-bottom:1px solid rgba(148,163,184,.2)'>" +
          "<span><code>" + esc(k.key_prefix) + "</code> " + esc(k.name) +
          (k.client_id ? " <small>(" + esc(k.client_id) + ")</small>" : "") + "</span>" + btn + "</div>";
      }).join("");
      setStatus("opsKeysList", html);
    } catch (e) {
      setStatus("opsKeysList", "<span style='color:var(--danger,#dc2626)'>加载失败：" + esc(e.message) + "</span>");
    }
  };

  window.opsCreateKey = async function () {
    var name = (el("opsKeyName") && el("opsKeyName").value || "").trim();
    var clientId = (el("opsKeyClient") && el("opsKeyClient").value || "").trim();
    if (!name) {
      setStatus("opsOutput", "请先输入子 Key 名称。");
      return;
    }
    try {
      var data = await reqJson("/api/v1-gateway/keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name, client_id: clientId }),
      });
      var key = (data.key && data.key.api_key) || "";
      setStatus("opsOutput", "<div>已创建子 Key（<strong>明文仅显示本次</strong>）：<code>" + esc(key) + "</code></div>");
      if (el("opsKeyName")) el("opsKeyName").value = "";
      if (el("opsKeyClient")) el("opsKeyClient").value = "";
      window.opsLoadKeys();
    } catch (e) {
      setStatus("opsOutput", "<span style='color:var(--danger,#dc2626)'>创建失败：" + esc(e.message) + "</span>");
    }
  };

  window.opsRevokeKey = async function (id) {
    try {
      await reqJson("/api/v1-gateway/keys/revoke", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: id }),
      });
      window.opsLoadKeys();
    } catch (e) {
      setStatus("opsOutput", "<span style='color:var(--danger,#dc2626)'>吊销失败：" + esc(e.message) + "</span>");
    }
  };
})();
