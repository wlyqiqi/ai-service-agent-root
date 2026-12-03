/* 澄元 · Widget 消息富渲染（客户侧 iframe 内）
 *
 * 解决什么：订单列表在 350px 气泡里被渲染成四列表格（或 ｜ 逐行列表）——
 * 单元格零内边距，`ORD-REFUND-1已付款2026-09-12` 直接粘成一串；窄屏下没有任何可读性。
 *
 * 做法：把「≥3 列」的表格 / ｜ 列表重建成卡片式记录列表（一行一条记录），
 * 用 DOM API 构建，不拼 innerHTML（消息内容来自模型，不引入 XSS 面）。
 *
 * 边界：
 * - 只处理 `.message-content`（客户侧气泡正文），不碰表单、卡片、坐席视图；
 * - 2 列及以下的表格不拆卡，交给 CSS 做常规表格排版；
 * - 无法识别的行原样保留，宁可不变也不乱改；
 * - Vue 重新渲染会丢我们的节点，靠 MutationObserver 补回；已处理的容器打标记，幂等。
 *
 * 配套样式：widget-rich-render.css。参见 docs/ops/chatwoot-widget-form.md §8。
 */
(function () {
  "use strict";

  if (window.__cyRichRender) return;
  window.__cyRichRender = true;

  var FLAG = "data-cy-records";
  var SEP_RE = /\s*｜\s*/;
  var AMOUNT_RE = /(?:THB|SGD|CNY|RMB|USD|HKD|MYR|IDR|VND|PHP|JPY|TWD)\s*[\d,]+(?:\.\d+)?|[¥$€]\s*[\d,]+(?:\.\d+)?/i;
  var DATE_RE = /^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$|^\d{1,2}[-/.]\d{1,2}$/;

  // 状态词表：只认这些短词，避免把整句话误判成状态。
  var STATUS_KIND = {
    已完成: "ok", 已送达: "ok", 已签收: "ok", 已退款: "ok", 已发货: "info",
    运输中: "info", 派送中: "info", 待发货: "wait", 待付款: "wait", 待收货: "wait",
    待处理: "wait", 处理中: "wait", 审核中: "wait", 退款中: "wait", 已付款: "wait",
    已取消: "bad", 已关闭: "bad",
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function statusKind(text) {
    var key = (text || "").trim();
    return key.length <= 6 ? STATUS_KIND[key] || "" : "";
  }

  /* 表头 → 列角色。认不出就交给逐格启发式。 */
  function roleOfHeader(text) {
    var t = (text || "").trim();
    if (/状态|进度/.test(t)) return "status";
    if (/金额|价格|费用|总额|合计|小计/.test(t)) return "amount";
    if (/时间|日期/.test(t)) return "date";
    if (/订单|单号|编号|运单/.test(t)) return "id";
    if (/商品|产品|品名|名称|项目/.test(t)) return "title";
    return "";
  }

  function guessRole(cell, isFirst) {
    if (statusKind(cell)) return "status";
    if (DATE_RE.test(cell)) return "date";
    if (AMOUNT_RE.test(cell)) return "amount";
    return isFirst ? "id" : "extra";
  }

  /* 一行的若干格 → 记录对象。roles 为空时逐格猜。 */
  function toRecord(cells, roles) {
    var rec = { id: "", title: "", status: "", date: "", amount: "", extra: [] };
    for (var i = 0; i < cells.length; i++) {
      var cell = (cells[i] || "").trim();
      if (!cell) continue;
      var role = (roles && roles[i]) || guessRole(cell, i === 0);
      if (role === "status" && !rec.status) rec.status = cell;
      else if (role === "date" && !rec.date) rec.date = cell;
      else if (role === "amount" && !rec.amount) rec.amount = cell;
      else if (role === "title" && !rec.title) rec.title = cell;
      else if (role === "id" && !rec.id) rec.id = cell;
      else rec.extra.push(cell);
    }
    return rec;
  }

  function renderRecord(rec) {
    var card = el("div", "cy-rec");

    var top = el("div", "cy-rec__top");
    var head = el("div", "cy-rec__head");
    if (rec.id) head.appendChild(el("span", "cy-rec__id", rec.id));
    if (rec.title) head.appendChild(el("span", "cy-rec__title", rec.title));
    top.appendChild(head);

    var kind = statusKind(rec.status);
    if (rec.status) {
      var pill = el("span", "cy-rec__pill", rec.status);
      if (kind) pill.className += " cy-rec__pill--" + kind;
      top.appendChild(pill);
    }
    card.appendChild(top);

    var metaBits = [];
    if (rec.date) metaBits.push(el("span", "cy-rec__date", rec.date));
    if (rec.amount) metaBits.push(el("span", "cy-rec__amt", rec.amount));
    rec.extra.forEach(function (text) {
      metaBits.push(el("span", "cy-rec__extra", text));
    });
    if (metaBits.length) {
      var meta = el("div", "cy-rec__meta");
      metaBits.forEach(function (bit, index) {
        if (index) meta.appendChild(el("span", "cy-rec__dot", "·"));
        meta.appendChild(bit);
      });
      card.appendChild(meta);
    }
    return card;
  }

  function renderList(records) {
    var wrap = el("div", "cy-records");
    wrap.setAttribute(FLAG, "1");
    records.forEach(function (rec) {
      wrap.appendChild(renderRecord(rec));
    });
    return wrap;
  }

  /* 表格 → 记录。≥3 列才拆（2 列信息表用常规表格更好读）。 */
  function fromTable(table) {
    var heads = Array.prototype.map.call(
      table.querySelectorAll("thead th"),
      function (th) { return th.textContent.trim(); }
    );
    var bodyRows = Array.prototype.map.call(
      table.querySelectorAll("tbody tr"),
      function (tr) {
        return Array.prototype.map.call(tr.children, function (cell) {
          return cell.textContent.trim();
        });
      }
    );
    if (!bodyRows.length) return null;
    var width = Math.max(heads.length, bodyRows[0].length);
    if (width < 3) return null;

    var roles = heads.map(roleOfHeader);
    var known = roles.filter(Boolean).length;
    var records = bodyRows.map(function (cells) {
      return toRecord(cells, known >= 2 ? roles : null);
    });
    return records.length ? records : null;
  }

  /* ｜ 逐行列表 → 记录。要求每行 ≥3 格，否则不动。 */
  function fromList(list) {
    var items = Array.prototype.filter.call(list.children, function (node) {
      return node.tagName === "LI";
    });
    if (items.length < 2) return null;

    var cellSets = items.map(function (li) {
      return li.textContent.split(SEP_RE).map(function (s) { return s.trim(); }).filter(Boolean);
    });
    var ok = cellSets.every(function (cells) { return cells.length >= 3; });
    if (!ok) return null;

    return cellSets.map(function (cells) { return toRecord(cells, null); });
  }

  /* <p> 里靠 <br> / 换行堆出来的逐行文本 → 记录。
     模型走「1. 2. 3.」时是 <ol>，走纯文本时是 <p>+<br>，两种都要接。
     同样要求每行 ≥3 格，避免把普通多行话术吃掉。 */
  function fromParagraph(p) {
    if (p.querySelector("table, ul, ol")) return null;
    var lines = String(p.innerText || p.textContent || "")
      .split(/\n+/)
      .map(function (s) { return s.trim(); })
      .filter(Boolean);
    if (lines.length < 2) return null;
    var cellSets = lines.map(function (line) {
      return line.split(SEP_RE).map(function (s) { return s.trim(); }).filter(Boolean);
    });
    var ok = cellSets.every(function (cells) { return cells.length >= 3; });
    if (!ok) return null;
    return cellSets.map(function (cells) { return toRecord(cells, null); });
  }

  /* 列表上方的「订单号 ｜ 下单时间 ｜ 金额 ｜ 状态」表头段落：拆成卡片后是噪音 */
  function dropHeaderParagraph(node) {
    var prev = node.previousElementSibling;
    if (!prev || prev.tagName !== "P") return;
    var text = prev.textContent.trim();
    if (text.indexOf("｜") === -1) return;
    if (!prev.querySelector("strong, b")) return;
    if (text.split(SEP_RE).length < 3) return;
    prev.remove();
  }

  function upgrade(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.getAttribute && root.getAttribute(FLAG)) return;

    var tables = root.querySelectorAll(".message-content table");
    Array.prototype.forEach.call(tables, function (table) {
      var records = fromTable(table);
      if (!records) return;
      table.replaceWith(renderList(records));
    });

    var lists = root.querySelectorAll(".message-content ul, .message-content ol");
    Array.prototype.forEach.call(lists, function (list) {
      var records = fromList(list);
      if (!records) return;
      dropHeaderParagraph(list);
      list.replaceWith(renderList(records));
    });

    // <p>+<br> 形态：模型没走列表标记时的逐行文本
    var paragraphs = root.querySelectorAll(".message-content p");
    Array.prototype.forEach.call(paragraphs, function (p) {
      var records = fromParagraph(p);
      if (!records) return;
      p.replaceWith(renderList(records));
    });
  }

  var pending = new Set();
  var frame = null;

  function flush() {
    frame = null;
    pending.forEach(function (node) {
      if (node.isConnected) upgrade(node);
    });
    pending.clear();
  }

  function queue(node) {
    if (!node || node.nodeType !== 1) return;
    if (node.closest && node.closest("[data-cy-records]")) return;
    pending.add(node);
    if (frame === null) frame = window.requestAnimationFrame(flush);
  }

  var observer = new MutationObserver(function (mutations) {
    // 自己替换节点也会触发观察；只对新增节点跑一遍，且 upgrade 幂等。
    for (var i = 0; i < mutations.length; i++) {
      var added = mutations[i].addedNodes;
      for (var j = 0; j < added.length; j++) {
        var node = added[j];
        if (node.nodeType !== 1) continue;
        if (node.matches && node.matches(".message-content table, .message-content ul, .message-content ol")) {
          queue(node.parentElement || node);
        } else if (node.querySelector && node.querySelector(".message-content")) {
          queue(node);
        }
      }
    }
  });

  function start() {
    observer.observe(document.body, { childList: true, subtree: true });
    Array.prototype.forEach.call(
      document.querySelectorAll(".message-content"),
      function (node) { upgrade(node); }
    );
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
  window.addEventListener("hashchange", start);
})();
